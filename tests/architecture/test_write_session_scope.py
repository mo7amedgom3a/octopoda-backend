"""Write routes commit before they answer.

``get_write_session`` commits after the handler returns. With FastAPI's default ``"request"`` scope
that happens *after* the response is sent, so a fast client could create a project, get ``201`` and
have its next request (``POST /projects/{id}/architectures``) answered ``404``. Every route must
reach it through ``WriteSession`` (``scope="function"``).
"""

from collections.abc import Iterable, Iterator

from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from starlette.routing import BaseRoute

from app.core.db.unit_of_work import get_write_session
from app.main import create_app


def _write_session_scopes(dependant: Dependant) -> list[str | None]:
    found = [dependant.scope] if dependant.call is get_write_session else []
    for sub in dependant.dependencies:
        found += _write_session_scopes(sub)
    return found


def _api_routes(routes: Iterable[BaseRoute]) -> Iterator[APIRoute]:
    """Every APIRoute, through included routers (FastAPI wraps those; they keep the original)."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif (inner := getattr(route, "original_router", None)) is not None:
            yield from _api_routes(inner.routes)


def test_every_write_session_commits_before_the_response() -> None:
    routes = list(_api_routes(create_app().routes))
    late = {
        f"{sorted(r.methods)} {r.path}"
        for r in routes
        if any(scope != "function" for scope in _write_session_scopes(r.dependant))
    }
    assert any(_write_session_scopes(r.dependant) for r in routes)  # the check sees something
    assert not late, f"use WriteSession (scope='function') in: {sorted(late)}"

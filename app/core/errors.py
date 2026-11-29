"""Stable error envelope: {"error": {code, message, paths, retryable, details, requestId}}.

Every error carries a ``requestId`` (from :class:`app.core.middleware.RequestIdMiddleware`) so a
client can quote it and we can find the request in the logs. Authentication errors add the standard
``WWW-Authenticate`` header.
"""

from collections.abc import Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class OctopodaError(Exception):
    """Base application error mapped to the stable API error envelope."""

    status_code: int = 400
    code: str = "OCTO_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        paths: list[str] | None = None,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.code
        self.status_code = status_code or self.status_code
        self.paths = paths or []
        self.retryable = retryable
        self.details = details or {}
        self.headers = headers or {}


class NotFoundError(OctopodaError):
    status_code = 404
    code = "OCTO_NOT_FOUND"


class ConflictError(OctopodaError):
    status_code = 409
    code = "OCTO_WH_409_CONFLICT"


class UnauthorizedError(OctopodaError):
    """Missing, malformed, expired or revoked credential."""

    status_code = 401
    code = "OCTO_ID_401_UNAUTHENTICATED"

    def __init__(self, message: str = "Authentication required", **kwargs: Any) -> None:
        headers = {"WWW-Authenticate": 'Bearer realm="octopoda"'}
        headers.update(kwargs.pop("headers", None) or {})
        super().__init__(message, headers=headers, **kwargs)


class ForbiddenError(OctopodaError):
    """Authenticated, but the role/scope does not allow this action."""

    status_code = 403
    code = "OCTO_ID_403_FORBIDDEN"


def _envelope(request: Request, code: str, message: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"code": code, "message": message, **extra}
    request_id = getattr(request.state, "request_id", None)
    if request_id:
        payload["requestId"] = request_id
    return {"error": payload}


def error_envelope(request: Request, code: str, message: str, **extra: Any) -> dict[str, Any]:
    """The stable error body, for handlers that must return a 4xx **and** still commit.

    A stored rejection (a rejected change set, a recorded conflict) cannot be raised: raising would
    roll the audit row back with the transaction. The handler returns a ``JSONResponse`` built here
    instead, so clients see exactly the same envelope as the exception handler produces.
    """
    return _envelope(request, code, message, **extra)


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(OctopodaError)
    async def _octopoda_error(request: Request, exc: OctopodaError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_envelope(
                request,
                exc.code,
                exc.message,
                paths=exc.paths,
                retryable=exc.retryable,
                details=exc.details,
            ),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=_envelope(
                request,
                "OCTO_VALIDATION_FAILED",
                "Request validation failed",
                details={"errors": _jsonable_errors(exc.errors())},
            ),
        )


def _jsonable_errors(errors: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the envelope JSON-serializable.

    ``RequestValidationError.errors()`` carries arbitrary objects: a model-level validator puts the
    raised exception itself in ``ctx``. Serializing that raises ``TypeError`` inside the handler
    (turning a 422 into a 500), so ``ctx`` values are stringified first.
    """
    cleaned: list[dict[str, Any]] = []
    for error in errors:
        entry: dict[str, Any] = {key: value for key, value in error.items() if key != "ctx"}
        if "ctx" in error:
            entry["ctx"] = {key: str(value) for key, value in error["ctx"].items()}
        cleaned.append(entry)
    return cleaned

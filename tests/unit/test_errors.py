"""The error envelope must survive every validation failure, including model-level validators.

A ``model_validator(mode="after")`` puts the raised exception itself into ``ctx``; a naive
``JSONResponse(content={"errors": exc.errors()})`` raises ``TypeError`` inside the handler and the
client sees a 500 instead of a 422.
"""

from typing import Self

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, model_validator

from app.core.errors import register_exception_handlers
from app.core.middleware import RequestIdMiddleware


class _Body(BaseModel):
    name: str | None = None

    @model_validator(mode="after")
    def _require_name(self) -> Self:
        if self.name is None:
            raise ValueError("name is required")
        return self


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestIdMiddleware)
    register_exception_handlers(app)

    @app.post("/thing")
    async def thing(body: _Body) -> dict[str, str]:
        return {"name": body.name or ""}

    return app


def test_model_validator_failure_is_a_422_json_envelope() -> None:
    with TestClient(_app()) as client:
        response = client.post("/thing", json={})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "OCTO_VALIDATION_FAILED"
    assert error["requestId"].startswith("req_")
    assert error["details"]["errors"][0]["ctx"]["error"] == "name is required"


def test_invalid_body_is_still_serializable() -> None:
    with TestClient(_app()) as client:
        response = client.post("/thing", content=b"not-json", headers={"content-type": "application/json"})

    assert response.status_code == 422
    assert response.json()["error"]["details"]["errors"]

"""Stable error envelope: {"error": {code, message, paths, retryable, requestId}}."""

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
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.code
        self.status_code = status_code or self.status_code
        self.paths = paths or []
        self.retryable = retryable
        self.details = details or {}


class NotFoundError(OctopodaError):
    status_code = 404
    code = "OCTO_NOT_FOUND"


class ConflictError(OctopodaError):
    status_code = 409
    code = "OCTO_WH_409_CONFLICT"


def _envelope(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, **extra}}


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(OctopodaError)
    async def _octopoda_error(_: Request, exc: OctopodaError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_envelope(
                exc.code, exc.message, paths=exc.paths, retryable=exc.retryable, details=exc.details
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=_envelope(
                "OCTO_VALIDATION_FAILED", "Request validation failed", details={"errors": exc.errors()}
            ),
        )

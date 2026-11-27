"""Liveness (/health) and readiness (/ready) probes."""

from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.core.cache.redis import get_redis
from app.core.db.session import ping_database
from app.core.temporal.client import get_temporal_client

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
async def ready() -> JSONResponse:
    checks: dict[str, Any] = {}

    try:
        await ping_database()
        checks["database"] = "ok"
    except Exception as exc:  # noqa: BLE001 - readiness reports any failure
        checks["database"] = f"error: {exc.__class__.__name__}"

    try:
        await get_redis().ping()
        checks["redis"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["redis"] = f"error: {exc.__class__.__name__}"

    client = get_temporal_client()
    if client is None:
        checks["temporal"] = "error: not connected"
    else:
        try:
            await client.service_client.check_health()
            checks["temporal"] = "ok"
        except Exception as exc:  # noqa: BLE001
            checks["temporal"] = f"error: {exc.__class__.__name__}"

    healthy = all(v == "ok" for v in checks.values())
    return JSONResponse(
        status_code=200 if healthy else 503,
        content={"status": "ok" if healthy else "degraded", "checks": checks},
    )

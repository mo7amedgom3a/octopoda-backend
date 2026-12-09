"""FastAPI application factory and ASGI entrypoint."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.deps import run_auto_scan, run_git_export
from app.api.health import router as health_router
from app.api.router import build_api_router
from app.core.cache.redis import close_redis, get_redis, init_redis
from app.core.config import Settings, get_settings
from app.core.db.session import dispose_engine, init_engine
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestIdMiddleware
from app.core.realtime.relay import run_relay
from app.core.realtime.ws_manager import RealtimeHub
from app.core.temporal.client import connect_temporal

log = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    init_engine(settings)
    init_redis(settings)
    app.state.hub = RealtimeHub(get_redis())
    relay = (
        asyncio.create_task(run_relay(interval=settings.realtime_interval_seconds), name="outbox-relay")
        if settings.realtime_enabled
        else None
    )
    auto_scan = (
        asyncio.create_task(run_auto_scan(settings), name="evidence-auto-scan")
        if settings.evidence_auto_scan_enabled
        else None
    )
    git_export = (
        asyncio.create_task(run_git_export(settings), name="git-export")
        if settings.git_export_enabled
        else None
    )
    try:
        await connect_temporal(settings)
    except Exception as exc:  # noqa: BLE001 - API stays up; /ready reports Temporal as down
        log.warning("temporal.connect_failed", error=str(exc))
    log.info("app.started", environment=settings.environment)
    yield
    for task in (relay, auto_scan, git_export):
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
    await app.state.hub.close()
    await close_redis()
    await dispose_engine()
    log.info("app.stopped")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)

    app = FastAPI(
        title="Octopoda API",
        version="0.1.0",
        debug=settings.debug,
        lifespan=lifespan,
    )
    app.state.settings = settings

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        # The browser client reads ETags for conditional GETs; MCP headers stay server-to-server.
        expose_headers=["ETag"],
    )
    # Added last → outermost, so even CORS/500 responses carry the request id.
    app.add_middleware(RequestIdMiddleware)
    register_exception_handlers(app)

    app.include_router(health_router)
    app.include_router(build_api_router(settings.api_prefix))
    return app


app = create_app()

"""Temporal worker entrypoint: `python -m app.worker.main`."""

import asyncio

from app.core.config import get_settings
from app.core.db.session import dispose_engine, init_engine
from app.core.logging import configure_logging, get_logger
from app.core.temporal.client import connect_temporal
from app.core.temporal.registry import collect_worker_startup
from app.core.temporal.worker import build_worker


async def run() -> None:
    settings = get_settings()
    configure_logging(settings)
    log = get_logger("worker")

    init_engine(settings)  # activities open sessions through app.core.db.session
    try:
        client = await connect_temporal(settings)
        for hook in collect_worker_startup():
            await hook(client, settings)
        worker = build_worker(client, settings)
        log.info("worker.started", task_queue=settings.temporal_task_queue)
        await worker.run()
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(run())

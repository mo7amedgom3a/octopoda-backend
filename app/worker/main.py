"""Temporal worker entrypoint: `python -m app.worker.main`."""

import asyncio

from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.core.temporal.client import connect_temporal
from app.core.temporal.worker import build_worker


async def run() -> None:
    settings = get_settings()
    configure_logging(settings)
    log = get_logger("worker")

    client = await connect_temporal(settings)
    worker = build_worker(client, settings)
    log.info("worker.started", task_queue=settings.temporal_task_queue)
    await worker.run()


if __name__ == "__main__":
    asyncio.run(run())

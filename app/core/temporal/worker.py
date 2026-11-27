"""Builds the Temporal worker for the main task queue."""

from temporalio.client import Client
from temporalio.worker import Worker

from app.core.config import Settings
from app.core.temporal.registry import collect_activities, collect_workflows


def build_worker(client: Client, settings: Settings) -> Worker:
    return Worker(
        client,
        task_queue=settings.temporal_task_queue,
        workflows=collect_workflows(),
        activities=collect_activities(),
    )

"""Worker-startup hook: keep the weekly pricing-ingest Temporal Schedule in place (idempotent).

Registered through ``ModuleSpec.worker_startup``. Does nothing unless
``COST_PRICING_INGEST_ENABLED=true``; when enabled it creates the schedule, or updates it in
place so a changed cron or region list takes effect on the next worker start.
"""

from typing import Any

from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
    ScheduleUpdate,
    ScheduleUpdateInput,
)

from app.core.config import Settings
from app.modules.cost.application.ingest.aws_mappers import AWS_OFFERS
from app.modules.cost.workflows.workflows import PricingIngestWorkflow

SCHEDULE_ID = "cost-pricing-ingest"
WORKFLOW_ID = "cost-pricing-ingest"


def ingest_request(settings: Settings, *, force: bool = False) -> dict[str, Any]:
    return {"regions": list(settings.cost_pricing_regions), "offers": list(AWS_OFFERS), "force": force}


def build_schedule(settings: Settings) -> Schedule:
    return Schedule(
        action=ScheduleActionStartWorkflow(
            PricingIngestWorkflow.run,
            ingest_request(settings),
            id=WORKFLOW_ID,
            task_queue=settings.temporal_task_queue,
        ),
        spec=ScheduleSpec(cron_expressions=[settings.cost_pricing_schedule_cron]),
        policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
    )


async def ensure_pricing_schedule(client: Client, settings: Settings) -> None:
    if not settings.cost_pricing_ingest_enabled:
        return
    schedule = build_schedule(settings)
    try:
        await client.create_schedule(SCHEDULE_ID, schedule)
    except ScheduleAlreadyRunningError:

        def _replace(_: ScheduleUpdateInput) -> ScheduleUpdate:
            return ScheduleUpdate(schedule=schedule)

        await client.get_schedule_handle(SCHEDULE_ID).update(_replace)


__all__ = ["SCHEDULE_ID", "WORKFLOW_ID", "build_schedule", "ensure_pricing_schedule", "ingest_request"]

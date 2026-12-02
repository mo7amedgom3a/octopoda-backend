"""Worker start hooks: the LangGraph checkpoint tables, and the weekly knowledge-ingest schedule."""

from __future__ import annotations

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
from app.modules.agents.workflows.workflows import KnowledgeIngestWorkflow

KNOWLEDGE_SCHEDULE_ID = "agents-knowledge-ingest"


async def ensure_checkpointer(client: Client, settings: Settings) -> None:
    if not settings.agents_durable or settings.agents_runtime != "langgraph":
        return
    from app.modules.agents.infrastructure.checkpoint import get_checkpointer  # noqa: PLC0415

    await get_checkpointer(settings)


def knowledge_schedule(settings: Settings) -> Schedule:
    return Schedule(
        action=ScheduleActionStartWorkflow(
            KnowledgeIngestWorkflow.run,
            {"catalog": True},
            id=KNOWLEDGE_SCHEDULE_ID,
            task_queue=settings.temporal_task_queue,
        ),
        spec=ScheduleSpec(cron_expressions=[settings.agents_knowledge_schedule_cron]),
        policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
    )


async def ensure_knowledge_schedule(client: Client, settings: Settings) -> None:
    """Create (or update in place) the weekly corpus ingest when enabled."""
    if not settings.agents_knowledge_ingest_enabled:
        return
    schedule = knowledge_schedule(settings)
    try:
        await client.create_schedule(KNOWLEDGE_SCHEDULE_ID, schedule)
    except ScheduleAlreadyRunningError:

        def _replace(_: ScheduleUpdateInput) -> ScheduleUpdate:
            return ScheduleUpdate(schedule=schedule)

        await client.get_schedule_handle(KNOWLEDGE_SCHEDULE_ID).update(_replace)


__all__ = ["KNOWLEDGE_SCHEDULE_ID", "ensure_checkpointer", "ensure_knowledge_schedule", "knowledge_schedule"]

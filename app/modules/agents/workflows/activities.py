"""Activities of ``AgentRunWorkflow``: run one segment of an agent run, expire an unanswered one.

They build their own sessions and runner through the composition root, like the evidence
activities. ``execute_run`` heartbeats while the graph thinks, so a dead worker is noticed within
the heartbeat timeout and the run continues on another worker from its last checkpoint.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any
from uuid import UUID

from temporalio import activity

from app.modules.agents.workflows.workflows import EXECUTE_RUN, EXPIRE_INTERRUPT, INGEST_KNOWLEDGE

HEARTBEAT_SECONDS = 10


@activity.defn(name=EXECUTE_RUN)
async def execute_run(params: dict[str, Any]) -> dict[str, Any]:
    from app.api.deps import build_agent_runner  # noqa: PLC0415 - avoids an import cycle
    from app.core.config import get_settings  # noqa: PLC0415
    from app.modules.agents.application.runner import ticket_from_payload  # noqa: PLC0415
    from app.modules.agents.infrastructure.checkpoint import get_checkpointer  # noqa: PLC0415

    settings = get_settings()
    ticket = ticket_from_payload(params["ticket"], resume=params.get("resume"))
    runner = build_agent_runner(settings, checkpointer=await get_checkpointer(settings))

    async def beat() -> None:
        while True:
            activity.heartbeat()
            await asyncio.sleep(HEARTBEAT_SECONDS)

    pulse = asyncio.create_task(beat())
    try:
        status = await runner.run(ticket)
    finally:
        pulse.cancel()
        with suppress(asyncio.CancelledError):
            await pulse
    return {"status": status, "runId": str(ticket.run_id)}


@activity.defn(name=EXPIRE_INTERRUPT)
async def expire_interrupt(run_id: str) -> None:
    """Nobody answered: close the run so the session can be used again."""
    from app.api.deps import close_unanswered_run  # noqa: PLC0415 - avoids an import cycle

    await close_unanswered_run(UUID(run_id))


@activity.defn(name=INGEST_KNOWLEDGE)
async def ingest_knowledge(params: dict[str, Any]) -> dict[str, Any]:
    """Built-in corpus + catalog kinds → chunks → embeddings (when configured) → upsert."""
    from app.api.deps import run_knowledge_ingest  # noqa: PLC0415 - avoids an import cycle

    activity.heartbeat()
    return await run_knowledge_ingest(include_catalog=bool(params.get("catalog", True)))


__all__ = ["execute_run", "expire_interrupt", "ingest_knowledge"]

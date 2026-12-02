"""``AgentRunWorkflow``: a durable agent run (A-AG-03).

Each segment of the run is one ``agents.execute_run`` activity (heartbeating; retried when a
worker dies, and the LangGraph checkpoint makes the retry continue instead of start over). When the
graph interrupts to ask the person, the workflow waits for the ``resume`` signal (or ``cancel``,
or the interrupt timeout) and runs the next segment with the answer. Deterministic: no I/O here.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy

EXECUTE_RUN = "agents.execute_run"
EXPIRE_INTERRUPT = "agents.expire_interrupt"
INGEST_KNOWLEDGE = "agents.ingest_knowledge"
HEARTBEAT_TIMEOUT = timedelta(seconds=30)


@workflow.defn(name="AgentRunWorkflow")
class AgentRunWorkflow:
    def __init__(self) -> None:
        self._resume: dict[str, Any] | None = None
        self._cancelled = False

    @workflow.run
    async def run(self, params: dict[str, Any]) -> dict[str, Any]:
        ticket = params["ticket"]
        timeout = timedelta(seconds=float(params.get("timeoutSeconds", 120)) + 30)
        wait = timedelta(seconds=float(params.get("interruptTimeoutSeconds", 86_400)))
        resume: dict[str, Any] | None = None
        segments = 0
        while True:
            segments += 1
            result: dict[str, Any] = await workflow.execute_activity(
                EXECUTE_RUN,
                {"ticket": ticket, "resume": resume},
                start_to_close_timeout=timeout,
                heartbeat_timeout=HEARTBEAT_TIMEOUT,
                retry_policy=RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=2)),
            )
            if result.get("status") != "interrupted":
                return {**result, "segments": segments}
            self._resume = None
            try:
                await workflow.wait_condition(
                    lambda: self._resume is not None or self._cancelled, timeout=wait
                )
            except TimeoutError:
                await workflow.execute_activity(
                    EXPIRE_INTERRUPT, ticket["runId"], start_to_close_timeout=timedelta(seconds=30)
                )
                return {"status": "expired", "segments": segments}
            if self._cancelled:
                return {"status": "cancelled", "segments": segments}
            resume = self._resume

    @workflow.signal
    def resume(self, payload: dict[str, Any]) -> None:
        self._resume = dict(payload)

    @workflow.signal
    def cancel(self) -> None:
        self._cancelled = True


@workflow.defn(name="KnowledgeIngestWorkflow")
class KnowledgeIngestWorkflow:
    """Re-ingest the RAG corpus (idempotent: only changed chunks are written and embedded)."""

    @workflow.run
    async def run(self, params: dict[str, Any]) -> dict[str, Any]:
        stats: dict[str, Any] = await workflow.execute_activity(
            INGEST_KNOWLEDGE,
            params,
            start_to_close_timeout=timedelta(minutes=30),
            heartbeat_timeout=timedelta(minutes=2),
            retry_policy=RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=10)),
        )
        return stats


__all__ = [
    "EXECUTE_RUN",
    "EXPIRE_INTERRUPT",
    "INGEST_KNOWLEDGE",
    "AgentRunWorkflow",
    "KnowledgeIngestWorkflow",
]

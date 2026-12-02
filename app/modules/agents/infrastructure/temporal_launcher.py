"""``RunLauncher`` over Temporal: one ``AgentRunWorkflow`` per run."""

from __future__ import annotations

from contextlib import suppress
from uuid import UUID

from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError

from app.core.config import Settings
from app.modules.agents.application.launcher import WORKFLOW, workflow_id
from app.modules.agents.application.runner import RunTicket, request_cancel, ticket_to_payload
from app.modules.agents.ports.outbound import JsonDict


class TemporalLauncher:
    durable = True

    def __init__(self, client: Client, settings: Settings) -> None:
        self._client = client
        self._settings = settings

    async def start(self, ticket: RunTicket) -> None:
        with suppress(WorkflowAlreadyStartedError):
            await self._client.start_workflow(
                WORKFLOW,
                {
                    "ticket": ticket_to_payload(ticket),
                    "timeoutSeconds": self._settings.agents_run_timeout_seconds,
                    "interruptTimeoutSeconds": self._settings.agents_interrupt_timeout_seconds,
                },
                id=workflow_id(ticket.run_id),
                task_queue=self._settings.temporal_task_queue,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )

    async def resume(self, run_id: UUID, payload: JsonDict) -> None:
        await self._client.get_workflow_handle(workflow_id(run_id)).signal("resume", payload)

    async def cancel(self, run_id: UUID) -> None:
        request_cancel(run_id)
        handle = self._client.get_workflow_handle(workflow_id(run_id))
        with suppress(RPCError):
            description = await handle.describe()
            if description.status == WorkflowExecutionStatus.RUNNING:
                await handle.signal("cancel")


__all__ = ["TemporalLauncher"]

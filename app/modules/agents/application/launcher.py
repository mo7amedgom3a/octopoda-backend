"""How a run is started, resumed and cancelled: in-process or as a Temporal workflow.

The API picks a ``RunLauncher`` (``app/api/deps.py``) after it committed the run row. In-process
runs have no checkpointer, so they never interrupt; durable runs are ``AgentRunWorkflow``
executions (``workflow id = agent-run-{run id}``) that wait for ``resume`` / ``cancel`` signals.
"""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from app.core.errors import ConflictError
from app.modules.agents.application.runner import AgentRunner, RunTicket, request_cancel, start_in_process
from app.modules.agents.ports.outbound import JsonDict

WORKFLOW = "AgentRunWorkflow"
ERROR_NOT_DURABLE = "OCTO_AGENT_409_NOT_DURABLE"


def workflow_id(run_id: UUID) -> str:
    return f"agent-run-{run_id}"


class RunLauncher(Protocol):
    durable: bool

    async def start(self, ticket: RunTicket) -> None: ...

    async def resume(self, run_id: UUID, payload: JsonDict) -> None: ...

    async def cancel(self, run_id: UUID) -> None: ...


class InProcessLauncher:
    durable = False

    def __init__(self, runner: AgentRunner) -> None:
        self._runner = runner

    async def start(self, ticket: RunTicket) -> None:
        start_in_process(self._runner, ticket)

    async def resume(self, run_id: UUID, payload: JsonDict) -> None:
        raise ConflictError(
            "Interrupted runs resume only with durable agents (AGENTS_DURABLE)", code=ERROR_NOT_DURABLE
        )

    async def cancel(self, run_id: UUID) -> None:
        request_cancel(run_id)


__all__ = ["WORKFLOW", "InProcessLauncher", "RunLauncher", "workflow_id"]

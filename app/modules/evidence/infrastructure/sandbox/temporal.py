"""A ``SandboxRunner`` that runs one plan through the execution engine's ``SandboxRunWorkflow``.

Version scans start that workflow as a child of ``ScanWorkflow``; callers that are not workflows
(an agent's draft verification inside an activity) start it directly and wait for the result.
"""

from __future__ import annotations

from typing import Any

from temporalio.client import Client

from app.core.temporal.contracts import SANDBOX_RUN_WORKFLOW
from app.modules.evidence.application.sandbox_input import sandbox_child_input
from app.modules.evidence.ports.outbound import CommandResult, SandboxResult, ScanPlan


class TemporalSandbox:
    def __init__(
        self,
        client: Client,
        *,
        actor: dict[str, Any],
        task_queue: str,
        execution_task_queue: str,
        ttl_seconds: int,
    ) -> None:
        self._client = client
        self._actor = actor
        self._task_queue = task_queue
        self._execution_task_queue = execution_task_queue
        self._ttl = ttl_seconds

    async def run(self, plan: ScanPlan) -> SandboxResult:
        payload = sandbox_child_input(
            plan.to_payload(),
            {
                "run_id": plan.run_id,
                "actor": self._actor,
                "ttl_seconds": self._ttl,
                "execution_task_queue": self._execution_task_queue,
            },
        )
        result: dict[str, Any] = await self._client.execute_workflow(
            SANDBOX_RUN_WORKFLOW, payload, id=f"sandbox-verify-{plan.run_id}", task_queue=self._task_queue
        )
        return SandboxResult(
            commands=tuple(
                CommandResult(
                    id=str(item.get("id")),
                    exit_code=int(item.get("exit_code", -1)),
                    stdout=str(item.get("stdout", "")),
                    stderr=str(item.get("stderr", "")),
                    timed_out=bool(item.get("timed_out", False)),
                    duration_ms=int(item.get("duration_ms", 0)),
                )
                for item in result.get("commands", [])
            ),
            workspace_id=result.get("workspace_id"),
            node_id=result.get("node_id"),
            runtime=result.get("runtime"),
        )


__all__ = ["TemporalSandbox"]

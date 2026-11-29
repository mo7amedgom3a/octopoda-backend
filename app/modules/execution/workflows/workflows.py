"""Workspace lifecycle workflow (deterministic orchestration only).

One long-lived workflow per workspace (id ``workspace-<uuid>``), running on the Python task queue.
Sandbox side effects are Go activities on the ``octopoda-execution`` queue, called **by name** with
plain JSON objects (see ``octopoda-execution-engine/api/contracts``). Status is persisted through a
Python activity so Postgres always reflects the last confirmed node state.

    PENDING → PROVISIONING → READY ⇄ (STOPPING → STOPPED → PROVISIONING) → DELETING → DELETED
                         ↘ FAILED (after compensation: the sandbox is destroyed)

Signals: ``stop``, ``start``, ``delete``. A timer deletes the workspace when it expires.
"""

from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError

RECORD_STATUS = "execution.record_workspace_status"

# Go activity names (stable contract).
PROVISION = "ProvisionWorkspace"
START = "StartWorkspace"
STOP = "StopWorkspace"
DESTROY = "DestroyWorkspace"

NON_RETRYABLE = [
    "OCTO_EXEC_INVALID_REQUEST",
    "OCTO_EXEC_IMAGE_REJECTED",
    "OCTO_EXEC_CAPACITY_EXCEEDED",
    "OCTO_EXEC_NOT_FOUND",
    "OCTO_EXEC_NOT_RUNNING",
]

_NODE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=30),
    maximum_attempts=5,
    non_retryable_error_types=NON_RETRYABLE,
)
_CLEANUP_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=5),
    maximum_interval=timedelta(minutes=2),
    maximum_attempts=20,
    non_retryable_error_types=["OCTO_EXEC_INVALID_REQUEST"],
)
_DB_RETRY = RetryPolicy(initial_interval=timedelta(seconds=1), maximum_interval=timedelta(seconds=30))


def _error_of(exc: BaseException) -> dict[str, str]:
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, ApplicationError):
            return {"code": cause.type or "OCTO_EXEC_NODE_ERROR", "message": cause.message}
        cause = cause.__cause__
    return {"code": "OCTO_EXEC_NODE_ERROR", "message": str(exc)}


@workflow.defn(name="WorkspaceLifecycleWorkflow")
class WorkspaceLifecycleWorkflow:
    def __init__(self) -> None:
        self._pending: list[str] = []
        self._status = "pending"
        self._p: dict[str, Any] = {}
        self._queue = "octopoda-execution"

    # --- signals & queries -------------------------------------------------------------------

    @workflow.signal(name="stop")
    def stop(self) -> None:
        self._pending.append("stop")

    @workflow.signal(name="start")
    def start(self) -> None:
        self._pending.append("start")

    @workflow.signal(name="delete")
    def delete(self) -> None:
        self._pending.append("delete")

    @workflow.query(name="status")
    def status(self) -> str:
        return self._status

    # --- main ---------------------------------------------------------------------------------

    @workflow.run
    async def run(self, params: dict[str, Any]) -> dict[str, Any]:
        self._p = params
        self._queue = str(params.get("execution_task_queue") or "octopoda-execution")
        ref = {"workspace_id": params["workspace_id"]}
        deadline = workflow.now() + timedelta(seconds=int(params["ttl_seconds"]))

        await self._record("provisioning")
        try:
            info = await self._node(PROVISION, self._provision_request(), limit=timedelta(minutes=15))
        except ActivityError as exc:
            await self._fail_and_destroy(ref, exc)
            return {"status": "failed"}
        await self._record("ready", info)

        while True:
            action = await self._next_action(deadline)
            if action in {"delete", "expire"}:
                await self._destroy(ref, reason=action)
                return {"status": "deleted", "reason": action}
            if action == "stop" and self._status == "ready":
                await self._record("stopping")
                try:
                    info = await self._node(STOP, ref, limit=timedelta(minutes=2))
                except ActivityError as exc:
                    await self._record("failed", error=_error_of(exc))
                    continue
                await self._record("stopped", info)
            elif action == "start" and self._status == "stopped":
                await self._record("provisioning")
                try:
                    info = await self._node(START, ref, limit=timedelta(minutes=5))
                except ActivityError as exc:
                    await self._record("failed", error=_error_of(exc))
                    continue
                await self._record("ready", info)

    async def _next_action(self, deadline: Any) -> str:
        remaining = (deadline - workflow.now()).total_seconds()
        if remaining <= 0:
            return "expire"
        try:
            await workflow.wait_condition(lambda: bool(self._pending), timeout=timedelta(seconds=remaining))
        except TimeoutError:
            return "expire"
        # A pending delete wins over anything queued before it.
        if "delete" in self._pending:
            self._pending.clear()
            return "delete"
        return self._pending.pop(0)

    # --- helpers ------------------------------------------------------------------------------

    def _provision_request(self) -> dict[str, Any]:
        p = self._p
        return {
            "workspace_id": p["workspace_id"],
            "org_id": p["org_id"],
            "project_id": p["project_id"],
            "user_id": p["user_id"],
            "image_key": p["image_key"],
            "profile": p["profile"],
        }

    async def _node(self, activity: str, payload: dict[str, Any], *, limit: timedelta) -> dict[str, Any]:
        result: dict[str, Any] = await workflow.execute_activity(
            activity,
            payload,
            task_queue=self._queue,
            start_to_close_timeout=limit,
            schedule_to_start_timeout=timedelta(minutes=2),  # no node polling → fail fast
            heartbeat_timeout=timedelta(seconds=45),
            retry_policy=_NODE_RETRY,
            result_type=dict,
        )
        return result

    async def _destroy(self, ref: dict[str, str], *, reason: str) -> None:
        await self._record("deleting")
        try:
            await workflow.execute_activity(
                DESTROY,
                ref,
                task_queue=self._queue,
                start_to_close_timeout=timedelta(minutes=3),
                schedule_to_start_timeout=timedelta(minutes=10),
                heartbeat_timeout=timedelta(seconds=45),
                retry_policy=_CLEANUP_RETRY,
                result_type=dict,
            )
        except ActivityError as exc:
            await self._record("failed", error=_error_of(exc))
            return
        await self._record(
            "deleted",
            error={"code": "OCTO_EXEC_EXPIRED", "message": "Workspace expired"}
            if reason == "expire"
            else None,
        )

    async def _fail_and_destroy(self, ref: dict[str, str], exc: ActivityError) -> None:
        error = _error_of(exc)
        workflow.logger.warning("provisioning failed: %s", error)
        try:  # compensation: never leave a half-provisioned sandbox behind
            await workflow.execute_activity(
                DESTROY,
                ref,
                task_queue=self._queue,
                start_to_close_timeout=timedelta(minutes=3),
                schedule_to_start_timeout=timedelta(minutes=10),
                retry_policy=_CLEANUP_RETRY,
                result_type=dict,
            )
        except ActivityError:
            workflow.logger.error("cleanup after failed provisioning also failed")
        await self._record("failed", error=error)

    async def _record(
        self, status: str, info: dict[str, Any] | None = None, *, error: dict[str, str] | None = None
    ) -> None:
        update: dict[str, Any] = {"workspace_id": self._p["workspace_uuid"], "status": status, "error": error}
        if info:
            update.update(
                node_id=info.get("node_id"),
                container_id=info.get("container_id"),
                runtime=info.get("runtime"),
            )
        await workflow.execute_activity(
            RECORD_STATUS,
            update,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_DB_RETRY,
        )
        self._status = status


__all__ = ["WorkspaceLifecycleWorkflow"]

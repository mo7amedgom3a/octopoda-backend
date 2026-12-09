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

from app.core.temporal.contracts import SANDBOX_RUN_INPUT_VERSION

RECORD_STATUS = "execution.record_workspace_status"
CREATE_SCAN_WORKSPACE = "execution.create_scan_workspace"

# Go activity names (stable contract).
PROVISION = "ProvisionWorkspace"
START = "StartWorkspace"
STOP = "StopWorkspace"
DESTROY = "DestroyWorkspace"
WRITE_FILES = "WriteWorkspaceFiles"
EXECUTE = "ExecuteWorkspaceCommand"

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

    @workflow.update(name="write_files")
    async def write_files(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Copy files into ``/workspace`` of the ready sandbox (the Terminal page's Load Terraform).

        Runs beside the main loop; the Go activity confines paths to the workspace directory."""
        files = _files_payload(payload.get("files"))
        result = await self._node(
            WRITE_FILES,
            {"workspace_id": self._p["workspace_id"], "files": files},
            limit=timedelta(minutes=3),
        )
        return {
            "files_written": int(result.get("files_written", 0)),
            "bytes_written": int(result.get("bytes_written", 0)),
        }

    @write_files.validator
    def _validate_write_files(self, payload: dict[str, Any]) -> None:
        # Rejected before it reaches history: only a ready sandbox can take files.
        if self._status != "ready":
            raise ApplicationError(
                f"Workspace is {self._status}; files need a ready workspace",
                type="OCTO_EXEC_NOT_RUNNING",
                non_retryable=True,
            )
        if not isinstance(payload.get("files"), dict) or not payload["files"]:
            raise ApplicationError("files must be a non-empty object", type="OCTO_EXEC_INVALID_REQUEST")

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


CREATE_SCAN_TIMEOUT = timedelta(minutes=2)
PROVISION_TIMEOUT = timedelta(minutes=15)
WRITE_FILES_TIMEOUT = timedelta(minutes=3)
DESTROY_TIMEOUT = timedelta(minutes=3)

_CREATE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=10),
    maximum_attempts=3,
)


def _files_payload(files: Any) -> list[dict[str, str]]:
    if not isinstance(files, dict):
        raise ApplicationError("files must be an object of path → content", non_retryable=True)
    return [
        {"path": str(path), "content": str(content)}
        for path, content in sorted(files.items(), key=lambda item: str(item[0]))
    ]


def _commands_payload(commands: Any) -> list[dict[str, Any]]:
    if not isinstance(commands, list):
        raise ApplicationError("commands must be a list", non_retryable=True)
    out: list[dict[str, Any]] = []
    for item in commands:
        if not isinstance(item, dict) or not isinstance(item.get("argv"), list):
            raise ApplicationError("each command needs an id and argv", non_retryable=True)
        out.append(
            {
                "id": str(item.get("id") or ""),
                "argv": [str(arg) for arg in item["argv"]],
                "cwd": str(item.get("cwd") or ""),
                "env": [str(entry) for entry in item.get("env") or []],
                "timeout_seconds": int(item.get("timeout_seconds") or 120),
            }
        )
    return out


def _scan_image(params: dict[str, Any]) -> str:
    """Only the scanner, or the workbench (offline providers) for a planned draft; never a user image.
    The workspace row stays a scanner-class scan sandbox: internal, capped per org, never listed."""
    return "workbench" if params.get("image_key") == "workbench" else "scanner"


@workflow.defn(name="SandboxRunWorkflow")
class SandboxRunWorkflow:
    """Provision a scanner workspace, seed files, run commands, destroy it, return the outputs.

    Called by evidence's ``ScanWorkflow`` as a child workflow. The workspace row is created by a
    Python activity so the API/DB stay in the loop; sandbox side effects are Go activities on the
    ``octopoda-execution`` queue. Every failure path compensates by destroying the sandbox.
    """

    @workflow.run
    async def run(self, params: dict[str, Any]) -> dict[str, Any]:
        if int(params.get("input_version", 0)) != SANDBOX_RUN_INPUT_VERSION:
            raise ApplicationError("unsupported SandboxRunWorkflow input version", non_retryable=True)
        queue = str(params.get("execution_task_queue") or "octopoda-execution")
        commands = _commands_payload(params.get("commands"))
        files = _files_payload(params.get("files"))

        created: dict[str, Any] = await workflow.execute_activity(
            CREATE_SCAN_WORKSPACE,
            {
                "org_id": params["org_id"],
                "project_id": params["project_id"],
                "user": params["user"],
                "idempotency_key": params["idempotency_key"],
                "ttl_seconds": int(params["ttl_seconds"]),
            },
            start_to_close_timeout=CREATE_SCAN_TIMEOUT,
            retry_policy=_CREATE_RETRY,
            result_type=dict,
        )
        workspace_uuid = str(created["workspace_uuid"])
        workspace_id = str(created["workspace_id"])
        ref = {"workspace_id": workspace_id}

        await self._record(workspace_uuid, "provisioning")
        try:
            info = await self._node(
                PROVISION,
                {
                    "workspace_id": workspace_id,
                    "org_id": params["org_id"],
                    "project_id": params["project_id"],
                    "user_id": str(params["user"].get("id") or "system"),
                    "image_key": _scan_image(params),
                    "profile": "medium" if _scan_image(params) == "workbench" else "small",
                },
                queue=queue,
                limit=PROVISION_TIMEOUT,
            )
        except ActivityError as exc:
            await self._cleanup(workspace_uuid, ref, queue, _error_of(exc))
            raise
        await self._record(workspace_uuid, "ready", info=info)

        try:
            await self._node(
                WRITE_FILES,
                {"workspace_id": workspace_id, "files": files},
                queue=queue,
                limit=WRITE_FILES_TIMEOUT,
            )
            results: list[dict[str, Any]] = []
            for command in commands:
                result = await self._node(
                    EXECUTE,
                    {
                        "workspace_id": workspace_id,
                        "command_id": command["id"],
                        "argv": command["argv"],
                        "cwd": command["cwd"],
                        "env": command["env"],
                        "timeout_seconds": command["timeout_seconds"],
                    },
                    queue=queue,
                    limit=timedelta(seconds=command["timeout_seconds"] + 60),
                )
                results.append(
                    {
                        "id": command["id"],
                        "exit_code": int(result.get("exit_code", 0)),
                        "stdout": str(result.get("stdout") or ""),
                        "stderr": str(result.get("stderr") or ""),
                        "timed_out": bool(result.get("timed_out", False)),
                        "duration_ms": int(result.get("duration_ms", 0)),
                    }
                )
        except ActivityError as exc:
            await self._cleanup(workspace_uuid, ref, queue, _error_of(exc))
            raise

        await self._record(workspace_uuid, "deleting")
        try:
            await self._node(DESTROY, ref, queue=queue, limit=DESTROY_TIMEOUT)
        except ActivityError as exc:
            error = _error_of(exc)
            await self._record(workspace_uuid, "failed", error=error)
            raise
        await self._record(workspace_uuid, "deleted")
        return {
            "workspace_id": workspace_id,
            "node_id": info.get("node_id"),
            "runtime": info.get("runtime"),
            "commands": results,
            "destroyed": True,
        }

    async def _cleanup(
        self,
        workspace_uuid: str,
        ref: dict[str, str],
        queue: str,
        error: dict[str, str],
    ) -> None:
        await self._record(workspace_uuid, "failed", error=error)
        try:
            await self._record(workspace_uuid, "deleting")
            await self._node(DESTROY, ref, queue=queue, limit=DESTROY_TIMEOUT)
        except ActivityError:
            workflow.logger.error("scan sandbox cleanup failed", extra={"workspace": workspace_uuid})
            return
        await self._record(workspace_uuid, "deleted")

    async def _node(
        self, activity: str, payload: dict[str, Any], *, queue: str, limit: timedelta
    ) -> dict[str, Any]:
        result: dict[str, Any] = await workflow.execute_activity(
            activity,
            payload,
            task_queue=queue,
            start_to_close_timeout=limit,
            schedule_to_start_timeout=timedelta(minutes=2),
            heartbeat_timeout=timedelta(seconds=45),
            retry_policy=_NODE_RETRY,
            result_type=dict,
        )
        return result

    async def _record(
        self,
        workspace_uuid: str,
        status: str,
        *,
        info: dict[str, Any] | None = None,
        error: dict[str, str] | None = None,
    ) -> None:
        update: dict[str, Any] = {"workspace_id": workspace_uuid, "status": status, "error": error}
        if info:
            update.update(
                node_id=info.get("node_id"),
                container_id=info.get("container_id"),
                runtime=info.get("runtime"),
            )
        try:
            await workflow.execute_activity(
                RECORD_STATUS,
                update,
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=_DB_RETRY,
            )
        except ActivityError:
            # A status write must never mask the real sandbox error.
            workflow.logger.warning("scan status write failed", extra={"status": status})


__all__ = ["SandboxRunWorkflow", "WorkspaceLifecycleWorkflow"]

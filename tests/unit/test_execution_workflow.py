"""WorkspaceLifecycleWorkflow against a time-skipping Temporal server and fake Go activities.

The fake activities are registered **by name** on the ``octopoda-execution`` queue, exactly as the Go
worker registers them, so this exercises the cross-language contract shape end to end.
"""

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from temporalio import activity
from temporalio.client import WorkflowHandle, WorkflowUpdateFailedError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from app.modules.execution.workflows.workflows import WorkspaceLifecycleWorkflow

FIXTURES = Path(__file__).parents[1] / "contract" / "execution"
MAIN_QUEUE = "test-main"
EXEC_QUEUE = "octopoda-execution"


class Recorder:
    def __init__(self, *, fail_provision: str | None = None) -> None:
        self.statuses: list[str] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail_provision = fail_provision

    def activities(self) -> tuple[list[Any], list[Any]]:
        @activity.defn(name="execution.record_workspace_status")
        async def record(update: dict[str, Any]) -> bool:
            self.statuses.append(update["status"])
            return True

        def info(ref: dict[str, Any], state: str) -> dict[str, Any]:
            return {
                "workspace_id": ref["workspace_id"],
                "node_id": "exec-node-1",
                "container_id": "octo-" + ref["workspace_id"],
                "runtime": "gvisor",
                "image_ref": "docker.io/hashicorp/terraform:1.9.8",
                "state": state,
            }

        @activity.defn(name="ProvisionWorkspace")
        async def provision(req: dict[str, Any]) -> dict[str, Any]:
            self.calls.append(("ProvisionWorkspace", req))
            if self.fail_provision:
                raise ApplicationError("node full", type=self.fail_provision, non_retryable=True)
            return info(req, "running")

        @activity.defn(name="StopWorkspace")
        async def stop(ref: dict[str, Any]) -> dict[str, Any]:
            self.calls.append(("StopWorkspace", ref))
            return info(ref, "stopped")

        @activity.defn(name="StartWorkspace")
        async def start(ref: dict[str, Any]) -> dict[str, Any]:
            self.calls.append(("StartWorkspace", ref))
            return info(ref, "running")

        @activity.defn(name="WriteWorkspaceFiles")
        async def write_files(req: dict[str, Any]) -> dict[str, Any]:
            self.calls.append(("WriteWorkspaceFiles", req))
            files = req["files"]
            return {
                "workspace_id": req["workspace_id"],
                "files_written": len(files),
                "bytes_written": sum(len(f["content"]) for f in files),
            }

        @activity.defn(name="DestroyWorkspace")
        async def destroy(ref: dict[str, Any]) -> dict[str, Any]:
            self.calls.append(("DestroyWorkspace", ref))
            return {"workspace_id": ref["workspace_id"], "container_removed": True, "storage_removed": True}

        return [record], [provision, stop, start, write_files, destroy]


def _params(ttl_seconds: int = 3600) -> dict[str, Any]:
    return {
        "workspace_uuid": str(uuid.uuid4()),
        "workspace_id": "ws_01JF3K9ZQ8XW2ABCDEFGHJKMNP",
        "org_id": "org_01JF3K9ZQ8XW2ABCDEFGHJKMNP",
        "project_id": "prj_01JF3K9ZQ8XW2ABCDEFGHJKMNP",
        "user_id": "usr_01JF3K9ZQ8XW2ABCDEFGHJKMNP",
        "profile": "small",
        "image_key": "terraform",
        "ttl_seconds": ttl_seconds,
        "execution_task_queue": EXEC_QUEUE,
    }


@pytest.fixture(scope="module")
async def env() -> Any:
    try:
        environment = await WorkflowEnvironment.start_time_skipping()
    except Exception as exc:  # noqa: BLE001 - the test server binary needs a download
        pytest.skip(f"Temporal test server unavailable: {exc}")
    yield environment
    await environment.shutdown()


async def _run(env: WorkflowEnvironment, rec: Recorder, params: dict[str, Any], body: Any) -> Any:
    py_acts, go_acts = rec.activities()
    async with (
        Worker(env.client, task_queue=MAIN_QUEUE, workflows=[WorkspaceLifecycleWorkflow], activities=py_acts),
        Worker(env.client, task_queue=EXEC_QUEUE, activities=go_acts),
    ):
        handle: WorkflowHandle[Any, Any] = await env.client.start_workflow(
            "WorkspaceLifecycleWorkflow",
            params,
            id=f"workspace-{params['workspace_uuid']}",
            task_queue=MAIN_QUEUE,
        )
        return await body(handle)


async def _wait_status(handle: WorkflowHandle[Any, Any], want: str) -> None:
    for _ in range(200):
        if await handle.query("status") == want:
            return
        await __import__("asyncio").sleep(0.05)
    raise AssertionError(f"workflow never reached {want}")


async def test_full_lifecycle_with_signals(env: WorkflowEnvironment) -> None:
    rec = Recorder()

    async def body(handle: WorkflowHandle[Any, Any]) -> Any:
        await _wait_status(handle, "ready")
        await handle.signal("stop")
        await _wait_status(handle, "stopped")
        await handle.signal("start")
        await _wait_status(handle, "ready")
        await handle.signal("delete")
        return await handle.result()

    result = await _run(env, rec, _params(), body)
    assert result == {"status": "deleted", "reason": "delete"}
    assert rec.statuses == [
        "provisioning", "ready", "stopping", "stopped", "provisioning", "ready", "deleting", "deleted",
    ]  # fmt: skip
    assert [name for name, _ in rec.calls] == [
        "ProvisionWorkspace", "StopWorkspace", "StartWorkspace", "DestroyWorkspace",
    ]  # fmt: skip


async def test_expiry_destroys_workspace(env: WorkflowEnvironment) -> None:
    rec = Recorder()

    async def body(handle: WorkflowHandle[Any, Any]) -> Any:
        return await handle.result()  # time-skipping fast-forwards the TTL timer

    result = await _run(env, rec, _params(ttl_seconds=120), body)
    assert result == {"status": "deleted", "reason": "expire"}
    assert rec.statuses[-2:] == ["deleting", "deleted"]


async def test_failed_provision_is_compensated(env: WorkflowEnvironment) -> None:
    rec = Recorder(fail_provision="OCTO_EXEC_CAPACITY_EXCEEDED")

    async def body(handle: WorkflowHandle[Any, Any]) -> Any:
        return await handle.result()

    result = await _run(env, rec, _params(), body)
    assert result == {"status": "failed"}
    assert rec.statuses == ["provisioning", "failed"]
    assert [name for name, _ in rec.calls] == [
        "ProvisionWorkspace",
        "DestroyWorkspace",
    ]  # no retry, cleanup ran


async def test_provision_request_matches_go_contract(env: WorkflowEnvironment) -> None:
    """The keys the workflow sends must be exactly the Go contract's golden fixture keys."""
    rec = Recorder()

    async def body(handle: WorkflowHandle[Any, Any]) -> Any:
        await _wait_status(handle, "ready")
        await handle.signal("delete")
        return await handle.result()

    await _run(env, rec, _params(), body)
    golden = json.loads((FIXTURES / "provision_request.json").read_text())
    sent = rec.calls[0][1]
    assert set(sent) == set(golden)
    destroy_ref = rec.calls[-1][1]
    assert set(destroy_ref) == {"workspace_id"}


async def test_write_files_update_reaches_the_node_only_when_ready(env: WorkflowEnvironment) -> None:
    """Load Terraform: an Update writes files through the Go activity; a stopped sandbox refuses."""
    rec = Recorder()

    async def body(handle: WorkflowHandle[Any, Any]) -> Any:
        await _wait_status(handle, "ready")
        result = await handle.execute_update("write_files", {"files": {"b/main.tf": "x", "a.tf": "yz"}})
        assert result == {"files_written": 2, "bytes_written": 3}
        await handle.signal("stop")
        await _wait_status(handle, "stopped")
        with pytest.raises(WorkflowUpdateFailedError) as failed:
            await handle.execute_update("write_files", {"files": {"a.tf": "x"}})
        assert getattr(failed.value.cause, "type", None) == "OCTO_EXEC_NOT_RUNNING"
        await handle.signal("delete")
        return await handle.result()

    params = _params()
    await _run(env, rec, params, body)
    writes = [req for name, req in rec.calls if name == "WriteWorkspaceFiles"]
    assert len(writes) == 1
    assert writes[0] == {
        "workspace_id": params["workspace_id"],
        "files": [{"path": "a.tf", "content": "yz"}, {"path": "b/main.tf", "content": "x"}],
    }

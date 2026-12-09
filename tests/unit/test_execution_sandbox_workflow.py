"""SandboxRunWorkflow against a time-skipping Temporal server and fake Go activities.

The fake activities are registered by the same stable names the Go worker uses, so this exercises
the cross-language contract and the compensation path without a node.
"""

import uuid
from typing import Any

import pytest
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from app.modules.execution.workflows.workflows import SandboxRunWorkflow

MAIN_QUEUE = "test-sandbox-main"
EXEC_QUEUE = "octopoda-execution"
WORKSPACE_UUID = str(uuid.uuid4())
WORKSPACE_ID = "ws_01JF3K9ZQ8XW2ABCDEFGHJKMNP"


class Recorder:
    def __init__(self, *, fail_provision: bool = False, image: str = "scanner") -> None:
        self.image = image
        self.provisioned: dict[str, Any] = {}
        self.statuses: list[str] = []
        self.calls: list[str] = []
        self.files: list[dict[str, str]] = []
        self.fail_provision = fail_provision

    def activities(self) -> tuple[list[Any], list[Any]]:
        @activity.defn(name="execution.create_scan_workspace")
        async def create(_: dict[str, Any]) -> dict[str, str]:
            self.calls.append("create_scan_workspace")
            return {"workspace_uuid": WORKSPACE_UUID, "workspace_id": WORKSPACE_ID}

        @activity.defn(name="execution.record_workspace_status")
        async def record(update: dict[str, Any]) -> bool:
            self.statuses.append(str(update["status"]))
            return True

        @activity.defn(name="ProvisionWorkspace")
        async def provision(req: dict[str, Any]) -> dict[str, Any]:
            self.calls.append("provision")
            assert req["workspace_id"] == WORKSPACE_ID
            assert req["image_key"] == self.image
            self.provisioned = dict(req)
            if self.fail_provision:
                raise ApplicationError("node full", type="OCTO_EXEC_CAPACITY_EXCEEDED", non_retryable=True)
            return {
                "workspace_id": WORKSPACE_ID,
                "node_id": "node-test",
                "container_id": "octo-" + WORKSPACE_ID,
                "runtime": "gvisor",
                "state": "running",
            }

        @activity.defn(name="WriteWorkspaceFiles")
        async def write(req: dict[str, Any]) -> dict[str, Any]:
            self.calls.append("write_files")
            self.files = list(req["files"])
            return {"workspace_id": WORKSPACE_ID, "files_written": len(self.files), "bytes_written": 1}

        @activity.defn(name="ExecuteWorkspaceCommand")
        async def execute(req: dict[str, Any]) -> dict[str, Any]:
            self.calls.append("execute:" + req["command_id"])
            return {
                "workspace_id": WORKSPACE_ID,
                "command_id": req["command_id"],
                "exit_code": 1 if req["command_id"] == "checkov" else 0,
                "duration_ms": 12,
                "timed_out": False,
                "stdout": "{}" if req["command_id"] == "checkov" else "",
                "stderr": "",
            }

        @activity.defn(name="DestroyWorkspace")
        async def destroy(_: dict[str, Any]) -> dict[str, Any]:
            self.calls.append("destroy")
            return {"workspace_id": WORKSPACE_ID, "container_removed": True, "storage_removed": True}

        return [create, record], [provision, write, execute, destroy]


def params() -> dict[str, Any]:
    return {
        "input_version": 1,
        "run_id": "3f1d1b2c-0000-4000-8000-000000000001",
        "org_id": "org_01JF3K9ZQ8XW2ABCDEFGHJKMNP",
        "project_id": "prj_01JF3K9ZQ8XW2ABCDEFGHJKMNP",
        "user": {"type": "user", "id": "usr_1", "name": "Mohamed"},
        "idempotency_key": "scan-3f1d1b2c-0000-4000-8000-000000000001",
        "ttl_seconds": 900,
        "image_key": "scanner",
        "profile": "small",
        "files": {"main.tf": 'resource "null_resource" "x" {}\n'},
        "commands": [
            {"id": "fmt", "argv": ["tofu", "fmt"], "cwd": "", "env": [], "timeout_seconds": 30},
            {
                "id": "checkov",
                "argv": ["checkov", "-d", "."],
                "cwd": "",
                "env": [],
                "timeout_seconds": 60,
            },
        ],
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


async def _run(env: WorkflowEnvironment, rec: Recorder, **override: Any) -> Any:
    py_acts, go_acts = rec.activities()
    async with (
        Worker(env.client, task_queue=MAIN_QUEUE, workflows=[SandboxRunWorkflow], activities=py_acts),
        Worker(env.client, task_queue=EXEC_QUEUE, activities=go_acts),
    ):
        handle = await env.client.start_workflow(
            "SandboxRunWorkflow",
            {**params(), **override},
            id=f"sandbox-scan-{uuid.uuid4()}",
            task_queue=MAIN_QUEUE,
        )
        return await handle.result()


async def test_provision_files_execute_and_destroy(env: WorkflowEnvironment) -> None:
    rec = Recorder()
    result = await _run(env, rec)

    assert result["workspace_id"] == WORKSPACE_ID
    assert result["destroyed"] is True
    assert [command["id"] for command in result["commands"]] == ["fmt", "checkov"]
    assert result["commands"][1]["exit_code"] == 1  # findings, not a failed scan
    assert rec.files == [{"path": "main.tf", "content": params()["files"]["main.tf"]}]
    assert rec.statuses == ["provisioning", "ready", "deleting", "deleted"]
    assert "destroy" in rec.calls


async def test_provision_failure_is_compensated(env: WorkflowEnvironment) -> None:
    rec = Recorder(fail_provision=True)
    with pytest.raises(Exception):  # noqa: B017 - the workflow must fail after compensation
        await _run(env, rec)

    assert "destroy" in rec.calls
    assert rec.statuses == ["provisioning", "failed", "deleting", "deleted"]


async def test_a_planned_draft_runs_in_the_workbench_on_a_medium_sandbox(env: WorkflowEnvironment) -> None:
    rec = Recorder(image="workbench")
    await _run(env, rec, image_key="workbench", profile="medium")
    assert rec.provisioned["image_key"] == "workbench"
    assert rec.provisioned["profile"] == "medium"


async def test_only_the_scan_images_can_be_asked_for(env: WorkflowEnvironment) -> None:
    rec = Recorder()
    await _run(env, rec, image_key="base", profile="large")
    assert rec.provisioned["image_key"] == "scanner"
    assert rec.provisioned["profile"] == "small"

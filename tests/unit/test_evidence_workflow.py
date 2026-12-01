"""ScanWorkflow: local and execution branches, child input shape, and the failure path."""

from typing import Any

import pytest
from temporalio import activity, workflow
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from app.modules.evidence.workflows.workflows import ScanWorkflow

MAIN_QUEUE = "test-evidence-main"
RUN_ID = "3f1d1b2c-0000-4000-8000-000000000001"


def plan() -> dict[str, Any]:
    return {
        "run_id": RUN_ID,
        "org_id": "org_1",
        "project_id": "prj_1",
        "architecture_id": "arc_1",
        "version_id": "ver_1",
        "graph_revision": 1,
        "observed_at": "2026-11-30T10:00:00+00:00",
        "sandbox_backend": "local",
        "files": {"main.tf": "terraform {}\n"},
        "commands": [{"id": "fmt", "argv": ["tofu", "fmt"], "cwd": "", "env": [], "timeout_seconds": 10}],
        "addresses": {},
        "source_addresses": {},
    }


def params() -> dict[str, Any]:
    return {
        "run_id": RUN_ID,
        "sandbox_backend": "local",
        "execution_task_queue": "octopoda-execution",
        "main_task_queue": MAIN_QUEUE,
        "actor": {"type": "user", "id": "usr_1", "name": "Mohamed"},
        "ttl_seconds": 900,
    }


@workflow.defn(name="SandboxRunWorkflow")
class FakeSandboxWorkflow:
    @workflow.run
    async def run(self, request: dict[str, Any]) -> dict[str, Any]:
        # Echo the input so the test can assert the child contract without workflow-global state.
        return {"workspace_id": "ws_1", "commands": [{"id": "fmt", "exit_code": 0}], "request": request}


class Recorder:
    def __init__(self, *, fail_prepare: bool = False) -> None:
        self.events: list[str] = []
        self.ingested: list[dict[str, Any]] = []
        self.fail_prepare = fail_prepare

    def activities(self) -> list[Any]:
        @activity.defn(name="evidence.prepare_run")
        async def prepare(_: str) -> dict[str, Any]:
            self.events.append("prepare")
            if self.fail_prepare:
                raise ApplicationError("version gone", type="OCTO_EV_404_NOT_FOUND", non_retryable=True)
            return plan()

        @activity.defn(name="evidence.run_local_commands")
        async def run_local(_: dict[str, Any]) -> dict[str, Any]:
            self.events.append("run_local")
            return {"commands": [{"id": "fmt", "exit_code": 0}]}

        @activity.defn(name="evidence.ingest_run")
        async def ingest(run_id: str, scan_plan: dict[str, Any], result: dict[str, Any]) -> None:
            self.events.append("ingest")
            self.ingested.append({"run_id": run_id, "plan": scan_plan, "result": result})

        @activity.defn(name="evidence.fail_run")
        async def fail(run_id: str, code: str, message: str) -> None:
            self.events.append("fail:" + code)

        return [prepare, run_local, ingest, fail]


@pytest.fixture(scope="module")
async def env() -> Any:
    try:
        environment = await WorkflowEnvironment.start_time_skipping()
    except Exception as exc:  # noqa: BLE001 - the test server binary needs a download
        pytest.skip(f"Temporal test server unavailable: {exc}")
    yield environment
    await environment.shutdown()


async def _start(env: WorkflowEnvironment, rec: Recorder, request: dict[str, Any]) -> Any:
    async with Worker(
        env.client,
        task_queue=MAIN_QUEUE,
        workflows=[ScanWorkflow, FakeSandboxWorkflow],
        activities=rec.activities(),
    ):
        handle = await env.client.start_workflow(
            "ScanWorkflow", request, id=f"evidence-{RUN_ID}", task_queue=MAIN_QUEUE
        )
        return await handle.result()


async def test_local_branch_prepares_runs_and_ingests(env: WorkflowEnvironment) -> None:
    rec = Recorder()
    result = await _start(env, rec, params())
    assert result == {"status": "finished"}
    assert rec.events == ["prepare", "run_local", "ingest"]
    assert rec.ingested[0]["plan"]["files"] == {"main.tf": "terraform {}\n"}


async def test_execution_branch_starts_the_sandbox_child(env: WorkflowEnvironment) -> None:
    rec = Recorder()
    request = {**params(), "sandbox_backend": "execution"}
    result = await _start(env, rec, request)

    assert result == {"status": "finished"}
    assert rec.events == ["prepare", "ingest"]
    child = rec.ingested[0]["result"]["request"]
    assert child["idempotency_key"] == f"scan-{RUN_ID}"
    assert child["files"] == {"main.tf": "terraform {}\n"}
    assert child["image_key"] == "scanner"


async def test_prepare_failure_is_recorded_on_the_run(env: WorkflowEnvironment) -> None:
    rec = Recorder(fail_prepare=True)
    result = await _start(env, rec, params())
    assert result["status"] == "failed"
    assert "fail:OCTO_EV_404_NOT_FOUND" in rec.events

"""The scan workflow: prepare → sandbox (execution child or local activity) → ingest.

Deterministic orchestration only: rendering, subprocesses, normalization and database writes live in
activities. The execution child is referenced by the stable name in ``app.core.temporal.contracts``
so this module never imports the execution module.
"""

from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError, ChildWorkflowError

from app.core.temporal.contracts import SANDBOX_RUN_INPUT_VERSION, SANDBOX_RUN_WORKFLOW
from app.modules.evidence.workflows.activities import (
    FAIL_RUN,
    INGEST_RUN,
    PREPARE_RUN,
    RUN_LOCAL_COMMANDS,
)

PREPARE_TIMEOUT = timedelta(minutes=2)
LOCAL_TIMEOUT = timedelta(minutes=15)
INGEST_TIMEOUT = timedelta(minutes=3)
FAIL_TIMEOUT = timedelta(minutes=1)

_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=30),
    maximum_attempts=3,
)
_FAIL_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=10),
    maximum_attempts=5,
)

SANDBOX_FAILED = "OCTO_EV_503_SANDBOX"
SCAN_FAILED = "OCTO_EV_500_SCAN"


def _error_code(exc: BaseException) -> str:
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, ApplicationError):
            return cause.type or SCAN_FAILED
        cause = cause.__cause__
    if isinstance(exc, ChildWorkflowError):
        return SANDBOX_FAILED
    return SCAN_FAILED


@workflow.defn(name="ScanWorkflow")
class ScanWorkflow:
    @workflow.run
    async def run(self, params: dict[str, Any]) -> dict[str, Any]:
        run_id = str(params["run_id"])
        try:
            plan: dict[str, Any] = await workflow.execute_activity(
                PREPARE_RUN,
                run_id,
                start_to_close_timeout=PREPARE_TIMEOUT,
                retry_policy=_RETRY,
                result_type=dict,
            )
            if params.get("sandbox_backend") == "execution":
                child_input = sandbox_child_input(plan, params)
                result: dict[str, Any] = await workflow.execute_child_workflow(
                    SANDBOX_RUN_WORKFLOW,
                    child_input,
                    id=f"sandbox-scan-{run_id}",
                    task_queue=params["main_task_queue"],
                )
            else:
                result = await workflow.execute_activity(
                    RUN_LOCAL_COMMANDS,
                    plan,
                    start_to_close_timeout=LOCAL_TIMEOUT,
                    retry_policy=_RETRY,
                    result_type=dict,
                )
            await workflow.execute_activity(
                INGEST_RUN,
                args=(run_id, plan, result),
                start_to_close_timeout=INGEST_TIMEOUT,
                retry_policy=_RETRY,
            )
            return {"status": "finished"}
        except Exception as exc:  # noqa: BLE001 - every failure is recorded on the run
            code = _error_code(exc)
            message = f"{exc.__class__.__name__}: {exc}"[:2000]
            try:
                await workflow.execute_activity(
                    FAIL_RUN,
                    args=(run_id, code, message),
                    start_to_close_timeout=FAIL_TIMEOUT,
                    retry_policy=_FAIL_RETRY,
                )
            except ActivityError:
                workflow.logger.error("could not record scan failure", extra={"run_id": run_id})
            return {"status": "failed", "code": code}


def sandbox_child_input(plan: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """The stable JSON shape consumed by ``execution.SandboxRunWorkflow`` (contract-tested)."""
    run_id = str(params["run_id"])
    return {
        "input_version": SANDBOX_RUN_INPUT_VERSION,
        "run_id": run_id,
        "org_id": plan["org_id"],
        "project_id": plan["project_id"],
        "user": params["actor"],
        "idempotency_key": f"scan-{run_id}",
        "ttl_seconds": int(params["ttl_seconds"]),
        "image_key": "scanner",
        "profile": "small",
        "files": plan["files"],
        "commands": plan["commands"],
        "execution_task_queue": params["execution_task_queue"],
    }


__all__ = ["ScanWorkflow", "sandbox_child_input"]

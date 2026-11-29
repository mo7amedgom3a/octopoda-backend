"""Temporal workflow definitions (deterministic orchestration only)."""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

from app.modules.terraform.workflows.activities import run_export, run_import

JOB_TIMEOUT = timedelta(minutes=5)
_RETRY = RetryPolicy(
    maximum_attempts=3,
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
)


@workflow.defn
class ImportPlanWorkflow:
    """One activity: sanitize → map → propose, with retries. Workflow id = job id."""

    @workflow.run
    async def run(self, job_id: str) -> None:
        await workflow.execute_activity(
            run_import, job_id, start_to_close_timeout=JOB_TIMEOUT, retry_policy=_RETRY
        )


@workflow.defn
class ExportModuleWorkflow:
    """One activity: render → validate → zip → store. Workflow id = job id."""

    @workflow.run
    async def run(self, job_id: str) -> None:
        await workflow.execute_activity(
            run_export, job_id, start_to_close_timeout=JOB_TIMEOUT, retry_policy=_RETRY
        )


__all__ = ["ExportModuleWorkflow", "ImportPlanWorkflow"]

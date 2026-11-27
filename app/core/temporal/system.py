"""System workflow used to verify the worker end to end."""

from datetime import timedelta

from temporalio import activity, workflow


@activity.defn
async def ping_activity() -> str:
    return "pong"


@workflow.defn
class SystemPingWorkflow:
    @workflow.run
    async def run(self) -> str:
        return await workflow.execute_activity(ping_activity, start_to_close_timeout=timedelta(seconds=10))

"""AgentRunWorkflow: segments, retry after a lost worker, interrupt → resume, cancel, expiry."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from app.modules.agents.workflows.workflows import EXECUTE_RUN, EXPIRE_INTERRUPT, AgentRunWorkflow

QUEUE = "test-agents"
RUN_ID = "0193a1b2-0000-7000-8000-000000000001"


def params(**extra: Any) -> dict[str, Any]:
    return {"ticket": {"runId": RUN_ID}, "timeoutSeconds": 30, "interruptTimeoutSeconds": 600, **extra}


class Script:
    """Fake activities: each segment returns the next scripted status (or raises)."""

    def __init__(self, *outcomes: str) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []
        self.expired: list[str] = []

    def activities(self) -> list[Any]:
        @activity.defn(name=EXECUTE_RUN)
        async def execute(payload: dict[str, Any]) -> dict[str, Any]:
            self.calls.append(payload)
            outcome = self.outcomes.pop(0)
            if outcome == "crash":
                raise RuntimeError("worker lost")
            return {"status": outcome, "runId": RUN_ID}

        @activity.defn(name=EXPIRE_INTERRUPT)
        async def expire(run_id: str) -> None:
            self.expired.append(run_id)

        return [execute, expire]


@pytest.fixture(scope="module")
async def env() -> Any:
    try:
        environment = await WorkflowEnvironment.start_time_skipping()
    except Exception as exc:  # noqa: BLE001 - the test server binary needs a download
        pytest.skip(f"Temporal test server unavailable: {exc}")
    yield environment
    await environment.shutdown()


async def test_one_segment_run(env: WorkflowEnvironment) -> None:
    script = Script("succeeded")
    async with Worker(
        env.client, task_queue=QUEUE, workflows=[AgentRunWorkflow], activities=script.activities()
    ):
        result = await env.client.execute_workflow(
            "AgentRunWorkflow", params(), id="agent-run-one", task_queue=QUEUE
        )
    assert result == {"status": "succeeded", "runId": RUN_ID, "segments": 1}
    assert script.calls == [{"ticket": {"runId": RUN_ID}, "resume": None}]


async def test_a_lost_worker_is_retried(env: WorkflowEnvironment) -> None:
    script = Script("crash", "succeeded")
    async with Worker(
        env.client, task_queue=QUEUE, workflows=[AgentRunWorkflow], activities=script.activities()
    ):
        result = await env.client.execute_workflow(
            "AgentRunWorkflow", params(), id="agent-run-retry", task_queue=QUEUE
        )
    assert result["status"] == "succeeded" and len(script.calls) == 2


async def _until(predicate: Any) -> None:
    for _ in range(200):
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


async def test_interrupt_waits_for_the_answer(env: WorkflowEnvironment) -> None:
    script = Script("interrupted", "succeeded")
    async with Worker(
        env.client, task_queue=QUEUE, workflows=[AgentRunWorkflow], activities=script.activities()
    ):
        handle = await env.client.start_workflow(
            "AgentRunWorkflow", params(), id="agent-run-interrupt", task_queue=QUEUE
        )
        await _until(lambda: len(script.calls) == 1)
        await handle.signal("resume", {"answer": "payments", "approve": True})
        result = await handle.result()
    assert result["status"] == "succeeded" and result["segments"] == 2
    assert script.calls[1]["resume"] == {"answer": "payments", "approve": True}


async def test_cancel_while_waiting(env: WorkflowEnvironment) -> None:
    script = Script("interrupted")
    async with Worker(
        env.client, task_queue=QUEUE, workflows=[AgentRunWorkflow], activities=script.activities()
    ):
        handle = await env.client.start_workflow(
            "AgentRunWorkflow", params(), id="agent-run-cancel", task_queue=QUEUE
        )
        await _until(lambda: len(script.calls) == 1)
        await handle.signal("cancel")
        result = await handle.result()
    assert result == {"status": "cancelled", "segments": 1}


async def test_an_unanswered_interrupt_expires(env: WorkflowEnvironment) -> None:
    script = Script("interrupted")
    async with Worker(
        env.client, task_queue=QUEUE, workflows=[AgentRunWorkflow], activities=script.activities()
    ):
        result = await env.client.execute_workflow(
            "AgentRunWorkflow", params(interruptTimeoutSeconds=60), id="agent-run-expire", task_queue=QUEUE
        )
    assert result == {"status": "expired", "segments": 1}
    assert script.expired == [RUN_ID]

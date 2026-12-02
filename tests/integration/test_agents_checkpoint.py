"""Durable runs on the real Postgres checkpointer (``agents`` schema): a run interrupted in one
"worker" is resumed by a fresh runtime, as a retried Temporal activity would."""

import asyncio
import json
import uuid

import pytest
import sqlalchemy as sa
from langchain_core.messages import AIMessage, BaseMessage
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.modules.agents.graph.runtime import LangGraphRuntime
from app.modules.agents.infrastructure.checkpoint import get_checkpointer
from app.modules.agents.ports.outbound import AgentRequest
from app.modules.agents.testing import harness
from app.modules.agents.testing.fake_llm import ScriptedRouter, contract_responder
from app.modules.agents.testing.fakes import FakeBackends, component
from tests.integration.test_agents_api import _database_ready

pytestmark = pytest.mark.skipif(not _database_ready(), reason="agents schema not available")


def _responder(messages: list[BaseMessage], tools: bool) -> AIMessage:
    if "router" in str(messages[0].content) and "Clarification" not in str(messages[-1].content):
        return AIMessage(content=json.dumps({"change": True, "steps": [], "question": "Which service?"}))
    return contract_responder(messages, tools)


def _world() -> FakeBackends:
    return FakeBackends(
        components=[component("main", "aws_vpc"), component("a", "aws_subnet", parent="main")]
    )


async def _scenario() -> tuple[dict[str, object] | None, str | None, int]:
    settings = get_settings()
    run_id = str(uuid.uuid4())
    rig = harness(_world())
    worker_a = LangGraphRuntime(ScriptedRouter(_responder), checkpointer=await get_checkpointer(settings))
    first = await worker_a.run(
        AgentRequest(agent="planner", text="Add a queue", architecture="a", run_id=run_id),
        rig.tools,
        rig.emit,
    )
    worker_b = LangGraphRuntime(ScriptedRouter(_responder), checkpointer=await get_checkpointer(settings))
    second = await worker_b.run(
        AgentRequest(
            agent="planner",
            text="Add a queue",
            architecture="a",
            run_id=run_id,
            resume={"answer": "payments"},
        ),
        rig.tools,
        rig.emit,
    )
    engine = create_async_engine(settings.database_url)
    try:
        async with engine.connect() as conn:
            rows = await conn.scalar(
                sa.text("SELECT count(*) FROM agents.checkpoints WHERE thread_id = :t"), {"t": run_id}
            )
            await conn.execute(
                sa.text("DELETE FROM agents.checkpoint_writes WHERE thread_id = :t"), {"t": run_id}
            )
            await conn.execute(
                sa.text("DELETE FROM agents.checkpoint_blobs WHERE thread_id = :t"), {"t": run_id}
            )
            await conn.execute(sa.text("DELETE FROM agents.checkpoints WHERE thread_id = :t"), {"t": run_id})
            await conn.commit()
    finally:
        await engine.dispose()
    return first.interrupt, second.proposal_id, int(rows or 0)


def test_interrupt_resumes_on_another_runtime() -> None:
    interrupt, proposal, checkpoints = asyncio.run(_scenario())
    assert interrupt == {"kind": "question", "prompt": "Which service?", "options": []}
    assert proposal is not None
    assert checkpoints > 3

"""The LangGraph runtime through the real API and Postgres (a scripted model, no provider).

Same lifecycle surface as the mock e2e: runs stream, tool calls and model calls are recorded with
tokens, one proposal is created and a person accepts it.
"""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import deps
from app.core.config import Settings, get_settings
from app.core.ids import IdPrefix, decode
from app.main import create_app
from app.modules.agents.graph.runtime import LangGraphRuntime
from app.modules.agents.ports.outbound import AgentRuntime
from app.modules.agents.testing.fake_llm import ScriptedRouter
from tests.integration.test_agents_api import (
    SETTINGS,
    _accept,
    _ask,
    _auth,
    _database_ready,
    _events,
    _handles,
    _purge,  # noqa: F401 - module cleanup fixture
    _session,
    _tenant,
)

pytestmark = pytest.mark.skipif(not _database_ready(), reason="agents schema not available")
ROUTER = ScriptedRouter()


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    def runtime(settings: Settings, *, checkpointer: Any | None = None) -> AgentRuntime:
        return LangGraphRuntime(ROUTER, token_budget=200_000, checkpointer=checkpointer)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(deps, "build_agent_runtime", runtime)
        with TestClient(create_app(SETTINGS)) as test_client:
            yield test_client


def _llm_calls(run_id: str) -> list[dict[str, Any]]:
    async def run() -> list[dict[str, Any]]:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                rows = await conn.execute(
                    sa.text(
                        "SELECT node, model, input_tokens, output_tokens "
                        "FROM agents.llm_calls WHERE run_id = :r"
                    ),
                    {"r": decode(run_id, IdPrefix.AGENT_RUN)},
                )
                return [dict(row._mapping) for row in rows]
        finally:
            await engine.dispose()

    return asyncio.run(run())


def test_langgraph_runs_end_to_end(client: TestClient) -> None:
    tenant = _tenant(client)
    catalog = client.get("/v1/agents", headers=_auth(tenant["token"])).json()
    assert catalog["runtime"] == "langgraph" and "agent.interrupt" in catalog["streamEvents"]
    session = _session(client, tenant)

    built = _ask(client, tenant, session, "Add an SQS queue with a dead letter queue for payments")
    assert built["status"] == "succeeded", built
    assert built["proposalId"] and built["report"]["review"]["ok"] is True
    assert built["report"]["promptVersion"]
    assert built["inputTokens"] > 0 and built["outputTokens"] > 0
    calls = _llm_calls(built["id"])
    assert {call["node"] for call in calls} >= {"route", "design", "summarize"}
    assert all(call["model"] == "scripted/model" for call in calls)

    events = [event for event in _events(session) if event["runId"] == built["id"]]
    seqs = [event["seq"] for event in events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert events[-1]["type"] == "agent.done"
    assert sum(1 for event in events if event["type"] == "agent.token") > 3

    _accept(client, tenant, built["proposalId"])
    handles = _handles(client, tenant)
    assert "payments-queue" in handles and "payments-queue-dlq" in handles

    answer = _ask(client, tenant, session, "What is in my architecture?")
    assert answer["status"] == "succeeded" and answer["proposalId"] is None
    assert "get_architecture" in [call["tool"] for call in answer["toolCalls"]]


def test_resume_needs_durable_runs(client: TestClient) -> None:
    tenant = _tenant(client)
    session = _session(client, tenant)
    run = _ask(client, tenant, session, "What is in my architecture?")
    resumed = client.post(
        f"/v1/agent/runs/{run['id']}/resume", headers=_auth(tenant["token"]), json={"answer": "yes"}
    )
    assert resumed.status_code == 409
    assert resumed.json()["error"]["code"] in {"OCTO_AGENT_409_NOT_DURABLE", "OCTO_AGENT_409_NOT_INTERRUPTED"}


def test_render_terraform_renders_a_proposal_draft(client: TestClient) -> None:
    from app.api.deps import build_agent_sandbox  # noqa: PLC0415

    tenant = _tenant(client)
    session = _session(client, tenant)
    built = _ask(client, tenant, session, "Add an SQS queue for payments")
    assert built["proposalId"], built
    architecture = decode(tenant["arc"], IdPrefix.ARCHITECTURE)

    async def render() -> tuple[dict[str, Any], dict[str, Any]]:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with async_sessionmaker(engine)() as db:
                org = await db.scalar(
                    sa.text("SELECT org_id FROM projects.architectures WHERE id = :a"), {"a": architecture}
                )
                backend = build_agent_sandbox(db, SETTINGS)
                head = await backend.render(org, architecture, None)
                draft = await backend.render(
                    org, architecture, decode(built["proposalId"], IdPrefix.PROPOSAL)
                )
                return head, draft
        finally:
            await engine.dispose()

    head, draft = asyncio.run(render())
    assert "error" not in draft, draft
    rendered = "".join(draft["content"].values())
    assert 'resource "aws_sqs_queue" "payments-queue"' in rendered
    assert 'resource "aws_sqs_queue"' not in "".join(head["content"].values())  # the head is unchanged
    assert "module.messaging.aws_sqs_queue.payments-queue" in draft["addresses"]

"""Every registered agent runtime satisfies the runtime contract (no database).

``langgraph`` runs with a scripted model; ``langgraph-offline`` has no model at all and must still
satisfy the contract through the deterministic skills (provider down, or out of budget).
"""

from collections.abc import Callable

import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.modules.agents.graph.runtime import LangGraphRuntime
from app.modules.agents.infrastructure.llm import GatewayModelRouter
from app.modules.agents.mock.runtime import MockRuntime
from app.modules.agents.ports.outbound import AgentRuntime
from app.modules.agents.testing import check_runtime, harness
from app.modules.agents.testing.fake_llm import ScriptedRouter
from app.modules.agents.testing.fakes import FakeBackends, component

RUNTIMES: dict[str, Callable[[], AgentRuntime]] = {
    "mock": MockRuntime,
    "langgraph": lambda: LangGraphRuntime(ScriptedRouter()),
    "langgraph-offline": lambda: LangGraphRuntime(ScriptedRouter(configured=False)),
    "langgraph-no-budget": lambda: LangGraphRuntime(ScriptedRouter(), token_budget=1),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(RUNTIMES))
async def test_runtime_contract(name: str) -> None:
    assert await check_runtime(RUNTIMES[name]()) == []


@pytest.mark.asyncio
async def test_harness_tools_run_without_a_database() -> None:
    rig = harness(
        FakeBackends(components=[component("main", "aws_vpc"), component("a", "aws_subnet", parent="main")])
    )
    printed = await rig.tools.call("get_architecture")
    assert "vpc main\n  subnet a" in printed["octo"]
    compiled = await rig.tools.call(
        "compile_dsl", text=printed["octo"] + "sqs jobs visibility_timeout_seconds=60\n"
    )
    assert compiled["ok"] and compiled["ops"][0]["component"]["overrides"] == {
        "visibility_timeout_seconds": 60
    }
    health = await rig.tools.call("get_sync_health")
    assert health["status"] == "healthy"
    proof = await rig.tools.call("request_proof")
    assert proof["error"]["code"] == "OCTO_AGENT_501_NOT_AVAILABLE"
    denied = await rig.tools.call("terraform_apply")
    assert "error" in denied and rig.emit.tool_calls[-1]["denied"] is True


def test_langgraph_runtime_is_unconfigured_without_a_provider() -> None:
    settings = Settings(
        openai_api_key=None,
        openai_api_base=None,
        openrouter_api_key=None,
        cloudflare_account_id=None,
        cloudflare_gateway_id=None,
        cloudflare_api_token=None,
    )
    runtime = LangGraphRuntime(GatewayModelRouter(settings))
    assert runtime.configured is False


def test_production_langgraph_accepts_a_direct_bedrock_model() -> None:
    settings = Settings(
        _env_file=None,
        environment="production",
        auth_jwt_secret=SecretStr("test-secret"),
        agents_runtime="langgraph",
        agents_model_strong="bedrock/anthropic.claude-3-7-sonnet-20250219-v1:0",
        openai_api_key=None,
        openai_api_base=None,
        openrouter_api_key=None,
        cloudflare_api_token=None,
        cloudflare_account_id=None,
        cloudflare_gateway_id=None,
    )

    assert GatewayModelRouter(settings).configured

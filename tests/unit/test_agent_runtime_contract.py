"""Every registered agent runtime satisfies the runtime contract (no database).

Adel: add the LangGraph runtime factory to ``RUNTIMES`` once it can run against the fakes.
"""

from collections.abc import Callable

import pytest

from app.modules.agents.mock.runtime import MockRuntime
from app.modules.agents.ports.outbound import AgentRuntime
from app.modules.agents.testing import check_runtime, harness
from app.modules.agents.testing.fakes import FakeBackends, component

RUNTIMES: dict[str, Callable[[], AgentRuntime]] = {"mock": MockRuntime}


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

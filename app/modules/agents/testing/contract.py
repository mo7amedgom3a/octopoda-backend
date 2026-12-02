"""The agent runtime contract: what any ``AgentRuntime`` (mock or LangGraph) must guarantee.

``check_runtime(runtime)`` runs each scenario on the in-memory harness and returns the broken
rules (empty list = compliant). ``tests/unit/test_agent_runtime_contract.py`` runs it for every
registered runtime; add yours to ``RUNTIMES`` there.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from app.modules.agents.application.tools import TOOL_NAMES, RunCancelledError
from app.modules.agents.domain.value_objects import AgentKind
from app.modules.agents.ports.outbound import AgentRequest, AgentRuntime
from app.modules.agents.testing.fakes import FakeBackends, component, harness


def _orders() -> FakeBackends:
    return FakeBackends(
        components=[
            component("main", "aws_vpc"),
            component("private-a", "aws_subnet", parent="main"),
            component("orders", "aws_lambda_function", parent="private-a", runtime="python3.13"),
            component("orders-queue", "aws_sqs_queue"),
            component("orders-db", "aws_db_instance", instance_class="db.t3.medium"),
        ],
        findings=[],
        estimate={"totalCents": 12_345, "currency": "USD", "lines": []},
    )


def _imported() -> FakeBackends:
    """A Terraform import with resources the catalog did not know at the time (``generic``)."""
    base = _orders()
    return FakeBackends(
        components=[
            *base.components,
            {**component("invoices", "generic", bucket="orders-invoices"), "terraformType": "aws_s3_bucket"},
            {**component("cdn", "generic"), "terraformType": "aws_cloudfront_distribution"},
        ],
        estimate=base.estimate,
    )


@dataclass(frozen=True, slots=True)
class Scenario:
    agent: str
    text: str
    expects_proposal: bool
    world: Callable[[], FakeBackends] = _orders


SCENARIOS: tuple[Scenario, ...] = (
    Scenario("chat", "What is in my architecture?", expects_proposal=False),
    Scenario("planner", "Add an S3 bucket for orders invoices", expects_proposal=True),
    Scenario("iac", "Add an SQS queue for payments", expects_proposal=True),
    Scenario("cost", "How can we reduce cost?", expects_proposal=True),
    Scenario("advisor", "Check reliability", expects_proposal=True),
    Scenario("security", "Review security findings", expects_proposal=False),
    Scenario("classifier", "Classify the imported components", expects_proposal=True, world=_imported),
)


async def check_runtime(runtime: AgentRuntime) -> list[str]:
    problems: list[str] = []
    specs = runtime.agents()
    kinds = [spec.kind for spec in specs]
    if len(kinds) != len(set(kinds)):
        problems.append("agent kinds must be unique")
    for spec in specs:
        if spec.kind not in {kind.value for kind in AgentKind}:
            problems.append(f"{spec.kind}: not an AgentKind")
        if not set(spec.tools) <= TOOL_NAMES:
            problems.append(f"{spec.kind}: declares unknown tools {sorted(set(spec.tools) - TOOL_NAMES)}")
    for scenario in SCENARIOS:
        if scenario.agent not in kinds:
            continue
        problems += await _run(runtime, scenario)
    problems += await _cancellation(runtime)
    return problems


async def _run(runtime: AgentRuntime, scenario: Scenario) -> list[str]:
    where = f"{scenario.agent}: {scenario.text!r}"
    rig = harness(scenario.world())
    outcome = await runtime.run(
        AgentRequest(agent=scenario.agent, text=scenario.text, architecture="test-arch"), rig.tools, rig.emit
    )
    problems: list[str] = []
    if not outcome.reply.strip():
        problems.append(f"{where}: empty reply")
    if not rig.emit.tokens:
        problems.append(f"{where}: the reply was not streamed with emit.token")
    if any(call["denied"] for call in rig.emit.tool_calls):
        problems.append(f"{where}: called a tool that does not exist")
    proposed = [proposal["proposalId"] for proposal in rig.fake.proposals]
    if len(proposed) > 1:
        problems.append(f"{where}: created {len(proposed)} proposals (one per run at most)")
    if outcome.proposal_id is not None and outcome.proposal_id not in proposed:
        problems.append(f"{where}: returned a proposal that propose_changes did not create")
    if proposed and outcome.proposal_id is None:
        problems.append(f"{where}: created a proposal but did not return it")
    if scenario.expects_proposal and not proposed:
        problems.append(f"{where}: expected a proposal")
    if not scenario.expects_proposal and proposed:
        problems.append(f"{where}: must not propose")
    return problems


async def _cancellation(runtime: AgentRuntime) -> list[str]:
    rig = harness(_orders())
    rig.emit.cancel = True
    try:
        await runtime.run(
            AgentRequest(agent="chat", text="What is in it?", architecture="test-arch"), rig.tools, rig.emit
        )
    except RunCancelledError:
        return []
    return ["a cancelled run must let RunCancelledError propagate (do not catch it)"]


__all__ = ["SCENARIOS", "Scenario", "check_runtime"]

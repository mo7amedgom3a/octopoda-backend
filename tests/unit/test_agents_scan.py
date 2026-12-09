"""Specialists scan the architecture as it is now, in a sandbox (not the last stored scan)."""

from __future__ import annotations

import pytest

from app.modules.agents.application.sessions import AgentInputError, _context
from app.modules.agents.application.skills import assess
from app.modules.agents.graph.runtime import LangGraphRuntime
from app.modules.agents.ports.outbound import AgentOutcome, AgentRequest, JsonDict
from app.modules.agents.testing import harness
from app.modules.agents.testing.fake_llm import ScriptedRouter
from app.modules.agents.testing.fakes import FakeBackends, component


def _world() -> FakeBackends:
    return FakeBackends(
        components=[component("invoices", "aws_s3_bucket"), component("orders", "aws_sqs_queue")]
    )


def _finding(world: FakeBackends, rule: str, handle: str, severity: str = "high") -> JsonDict:
    target = next(item for item in world.components if item["handle"] == handle)
    return {
        "ruleId": rule,
        "severity": severity,
        "title": f"{rule} on {handle}",
        "componentId": target["id"],
        "handle": handle,
    }


async def _run(world: FakeBackends, agent: str, text: str, **context: object) -> AgentOutcome:
    rig = harness(world)
    return await LangGraphRuntime(ScriptedRouter(configured=False)).run(
        AgentRequest(agent=agent, text=text, architecture="a", context=dict(context)), rig.tools, rig.emit
    )


@pytest.mark.asyncio
async def test_security_scans_the_current_architecture_even_when_nothing_is_stored() -> None:
    world = _world()  # no stored findings: the old answer was "no open findings"
    world.verify_result = {
        "ok": False,
        "steps": [],
        "diagnostics": [],
        "findings": [_finding(world, "CKV_AWS_19", "invoices")],
    }
    outcome = await _run(world, "security", "can you analyze the security?")

    assert [v for v in world.verifications if v["scan"]] == [
        {
            "proposalId": None,
            "scan": True,
            "runId": world.verifications[0]["runId"],
            "ops": None,
            "plan": False,
        }
    ]
    assert outcome.report["scan"]["source"] == "sandbox"
    assert outcome.report["scan"]["bySeverity"]["high"] == 1
    assert outcome.proposal_id is not None  # KMS encryption for `invoices`
    assert "Scanned the current architecture" in outcome.reply


@pytest.mark.asyncio
async def test_without_a_sandbox_security_falls_back_to_the_stored_scan_and_says_so() -> None:
    world = _world()
    world.findings = [_finding(world, "CKV_AWS_27", "orders")]
    world.verify_result = {"error": {"code": "OCTO_AGENT_503_SANDBOX", "message": "The sandbox is down"}}
    outcome = await _run(world, "security", "is it secure?")
    assert outcome.report["scan"]["source"] == "stored"
    assert outcome.proposal_id is not None  # still fixes the stored finding
    assert "The sandbox was unavailable (The sandbox is down)" in outcome.reply


@pytest.mark.asyncio
async def test_security_and_the_advisor_share_one_scan() -> None:
    world = _world()
    outcome = await _run(world, "planner", "make it production-ready and secure")
    scans = [v for v in world.verifications if v["scan"]]
    assert len(scans) == 1
    assert outcome.report["scan"]["source"] == "sandbox"


@pytest.mark.asyncio
async def test_the_reviewer_reports_what_a_proposal_introduces() -> None:
    world = _world()
    world.verify_results = [
        {
            "ok": True,
            "steps": [],
            "diagnostics": [],
            "findings": [_finding(world, "CKV_AWS_21", "invoices", "low")],
        },
        {
            "ok": False,
            "steps": [],
            "diagnostics": [],
            "findings": [
                _finding(world, "CKV_AWS_21", "invoices", "low"),
                _finding(world, "CKV_AWS_27", "orders"),
            ],
        },
    ]
    outcome = await _run(world, "reviewer", "review it", proposalId="00000000-0000-0000-0000-000000000001")
    review = outcome.report["securityReview"]
    assert review["introduced"] == ["high: CKV_AWS_27 on orders on `orders` (CKV_AWS_27)"]
    assert review["blocking"] == 1 and review["resolved"] == []
    assert outcome.report["review"]["ok"] is False
    assert "New: high: CKV_AWS_27" in outcome.reply
    assert [v["proposalId"] for v in world.verifications] == [None, "00000000-0000-0000-0000-000000000001"]


@pytest.mark.asyncio
async def test_a_scanner_that_did_not_run_is_never_read_as_clean() -> None:
    world = _world()
    world.findings = [_finding(world, "CKV_AWS_27", "orders")]
    world.verify_result = {
        "ok": True,
        "steps": [{"id": "fmt", "ok": True}, {"id": "checkov", "ok": False, "exitCode": 127}],
        "diagnostics": [],
        "findings": [],
    }
    outcome = await _run(world, "security", "is it secure?")
    assert outcome.report["scan"]["source"] == "stored"
    assert "Checkov did not run (exit 127)" in outcome.reply
    assert outcome.proposal_id is not None


# --- assess (git onboarding): the proposal's architecture, report only -------------------------

PROPOSAL = "00000000-0000-0000-0000-000000000002"


@pytest.mark.asyncio
async def test_assess_reports_on_the_architecture_the_proposal_produces() -> None:
    world = _world()
    world.proposal_graphs[PROPOSAL] = {
        "revision": 2,
        "components": [*world.components, component("api", "aws_lambda_function")],
        "connections": [],
    }
    world.verify_results = [
        {"ok": True, "steps": [], "diagnostics": [], "findings": []},  # the head
        {
            "ok": False,
            "steps": [],
            "diagnostics": [],
            "findings": [_finding(world, "CKV_AWS_27", "orders")],  # the proposal
        },
    ]
    outcome = await _run(world, "assess", "assess it", proposalId=PROPOSAL)

    assessment = outcome.report["assessment"]
    assert assessment["proposalId"] == PROPOSAL
    assert assessment["components"] == 3
    assert assessment["kinds"]["aws_lambda_function"] == 1
    assert assessment["security"]["blocking"] == 1
    assert assessment["security"]["introduced"] == ["high: CKV_AWS_27 on orders on `orders` (CKV_AWS_27)"]
    assert assessment["review"]["verdict"] == "blocked"
    assert {"levers", "advice"} <= set(assessment["cost"])
    assert outcome.proposal_id is None  # an assessment never proposes
    assert "**Assessment: Blocked**" in outcome.reply
    assert [v["proposalId"] for v in world.verifications if v["scan"]] == [None, PROPOSAL]


@pytest.mark.asyncio
async def test_assess_without_the_proposal_says_so() -> None:
    outcome = await _run(_world(), "assess", "assess it", proposalId=PROPOSAL)  # nothing seeded
    assert "assessment" not in outcome.report
    assert "I could not assess the proposal" in outcome.reply


def test_assess_review_verdicts() -> None:
    assert assess.review({"security": {"blocking": 0, "bySeverity": {}}})["verdict"] == "ok"
    attention = assess.review({"security": {"bySeverity": {"medium": 1}}, "cost": {"proposedCents": 1200}})
    assert attention["verdict"] == "attention"
    assert "About $12.00/month once applied." in attention["notes"]


def test_the_onboarding_context_is_validated() -> None:
    assert _context({"onboarding": {"id": "onb_abc", "extra": 1}, "other": 2}) == {
        "onboarding": {"id": "onb_abc"}
    }
    with pytest.raises(AgentInputError):
        _context({"onboarding": "onb_abc"})

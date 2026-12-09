"""Requirements as choices before a design (A1 human-in-the-loop): the question bank, the sizing
rules, the resume contract, and the LangGraph flow analyze → choices → design → review → propose."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.modules.agents.application import requirements as reqs
from app.modules.agents.application.sessions import ERROR_ANSWERS, AgentInputError, _choice_payload
from app.modules.agents.graph.runtime import LangGraphRuntime
from app.modules.agents.ports.outbound import AgentRequest
from app.modules.agents.testing import harness
from app.modules.agents.testing.fake_llm import ScriptedRouter, contract_responder
from app.modules.agents.testing.fakes import FakeBackends

REPO = "https://github.com/AymanMahmoud33/dar-al-oud-store"
REPOSITORY = {
    "fullName": "AymanMahmoud33/dar-al-oud-store",
    "url": REPO,
    "files": [
        {"path": "README.md", "content": "# Dar Al-Oud\nFlask store, MySQL. /admin/orders for the owner."},
        {"path": "app.py", "content": "from flask import Flask\n@app.route('/admin/orders')"},
    ],
    "profile": {
        "overview": "Flask storefront with MySQL and product images.",
        "technologies": ["Flask", "MySQL"],
        "frameworks": ["Flask"],
        "databases": ["MySQL"],
        "assetDirectories": ["images/"],
    },
}
LOW = {
    "users": "100_1k",
    "activity": "evenings",
    "budget": "lt50",
    "availability": "business",
    "data": "customers",
}


# --- pure ------------------------------------------------------------------------------------------


def test_the_bank_only_holds_choice_questions() -> None:
    for question in reqs.questionnaire(REPOSITORY):
        assert reqs.MIN_OPTIONS <= len(question.options) <= reqs.MAX_OPTIONS
        assert question.recommended in {option.id for option in question.options}
    ids = [question.id for question in reqs.questionnaire(REPOSITORY)]
    assert ids[:5] == ["users", "activity", "budget", "availability", "data"]
    assert "admin" in ids  # the repo has an admin page
    assert "admin" not in [question.id for question in reqs.questionnaire()]


def test_tailor_keeps_bank_options_and_validates_extra_questions() -> None:
    base = reqs.questionnaire()
    tailored = reqs.tailor(
        base,
        [
            {"id": "users", "prompt": "How many shoppers?", "options": [{"id": "x", "label": "hijack"}]},
            {
                "id": "payments",
                "prompt": "Pay online?",
                "options": [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}],
            },
            {"id": "free", "prompt": "Describe your app", "options": []},  # open question: dropped
            {
                "id": "BAD ID",
                "prompt": "x",
                "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
            },
            {
                "id": "extra2",
                "prompt": "Two?",
                "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
            },
            {
                "id": "extra3",
                "prompt": "Three?",
                "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
            },
        ],
    )
    users = tailored[0]
    assert users.prompt == "How many shoppers?" and users.options == reqs.BANK["users"].options
    assert [question.id for question in tailored[5:]] == ["payments", "extra2"]  # at most two extra
    assert tailored[5].recommended == "yes"


def test_answers_are_validated_against_the_offered_options() -> None:
    payload = reqs.interrupt_payload(reqs.questionnaire(), "Size it")
    clean = reqs.validate_answers(payload, LOW)
    assert clean["budget"] == ["lt50"]
    assert reqs.answer_labels(payload, clean)[2] == "What monthly AWS budget should it fit: Under $50"
    for broken, message in (
        ({**LOW, "budget": "free"}, "Unknown option"),
        ({key: value for key, value in LOW.items() if key != "data"}, "Answer the question"),
        ({**LOW, "users": ["lt100", "gt10k"]}, "Pick one option"),
        ({**LOW, "colour": "blue"}, "Unknown question"),
    ):
        with pytest.raises(reqs.AnswerError, match=message):
            reqs.validate_answers(payload, broken)


def test_sizing_follows_need_capped_by_budget() -> None:
    def answers(**overrides: str) -> dict[str, list[str]]:
        return {key: [value] for key, value in {**LOW, **overrides}.items()}

    lean = reqs.sizing(answers())
    assert (lean.tier, lean.aurora_min_acu, lean.auto_pause_seconds, lean.reader) == ("lean", 0.0, 300, False)
    steady = reqs.sizing(answers(activity="steady"))
    assert steady.auto_pause_seconds is None and steady.aurora_min_acu == 0.5
    capped = reqs.sizing(answers(availability="high"))  # needs resilient, the budget allows lean
    assert capped.tier == "lean" and any("budget limits" in note for note in capped.notes)
    resilient = reqs.sizing(answers(availability="high", budget="gt1k"))
    assert resilient.tier == "resilient" and resilient.reader is True
    assert reqs.sizing(answers(), shift=1).tier == "standard"
    assert reqs.sizing(answers(), shift=-1).tier == "lean"  # clamped


def test_budget_fit_after_pricing() -> None:
    answers = {key: [value] for key, value in LOW.items()}
    report: dict[str, Any] = {"requirements": reqs.summary(answers, []), "cost": {"proposedCents": 4_200}}
    reqs.record_budget_fit(report)
    assert report["budgetFit"] == {
        "budget": "Under $50",
        "capCents": 5_000,
        "proposedCents": 4_200,
        "fits": True,
    }
    report["cost"]["proposedCents"] = 9_000
    reqs.record_budget_fit(report)
    assert report["budgetFit"]["fits"] is False


# --- the graph -------------------------------------------------------------------------------------


def _responder(messages: list[BaseMessage], tools: bool) -> AIMessage:
    if "A3 architect" in str(messages[0].content):
        return AIMessage(content="not json")  # use the deterministic Flask recipe: stable ops
    return contract_responder(messages, tools)


def _request(text: str, run_id: str, **extra: Any) -> AgentRequest:
    return AgentRequest(agent="planner", text=text, architecture="dar", run_id=run_id, **extra)


def _kinds(proposal: dict[str, Any]) -> set[str]:
    return {op["component"]["kind"] for op in proposal["ops"] if op["op"] == "component.add"}


@pytest.mark.asyncio
async def test_repo_design_asks_choices_then_reviews_before_proposing() -> None:
    runtime = LangGraphRuntime(ScriptedRouter(_responder), checkpointer=InMemorySaver())
    rig = harness(FakeBackends(repository_result=REPOSITORY))
    text = f"Design an AWS architecture for {REPO}"

    asked = await runtime.run(_request(text, "run-r1"), rig.tools, rig.emit)
    assert asked.interrupt is not None and asked.interrupt["kind"] == "choices"
    ids = [question["id"] for question in asked.interrupt["questions"]]
    assert ids[:5] == ["users", "activity", "budget", "availability", "data"]
    assert "payments" in ids  # the model added a repo-specific choice question
    assert asked.interrupt["questions"][0]["prompt"] == "How many shoppers visit in a month?"
    assert "What I found" in asked.reply and not rig.fake.proposals
    repo_calls = [call for call in rig.emit.tool_calls if call["tool"] == "inspect_github_repository"]

    answers = {**LOW, "admin": "restricted", "payments": "on_delivery"}
    clean = reqs.validate_answers(asked.interrupt, answers)
    review = await runtime.run(_request(text, "run-r1", resume={"answers": clean}), rig.tools, rig.emit)
    assert review.interrupt is not None and review.interrupt["stage"] == "review"
    options = [option["id"] for option in review.interrupt["questions"][0]["options"]]
    assert options == ["create", "resilient", "cancel"]  # already lean: no "cheaper"
    assert "Design (lean)" in review.reply and "pauses after 5 min idle" in review.reply
    assert not rig.fake.proposals  # nothing proposed before the person says so
    # the repository was read once for the whole run, not again after the pause
    assert [call for call in rig.emit.tool_calls if call["tool"] == "inspect_github_repository"] == repo_calls

    sturdier = await runtime.run(
        _request(text, "run-r1", resume={"answers": {"decision": ["resilient"]}}), rig.tools, rig.emit
    )
    assert sturdier.interrupt is not None and "Design (standard)" in sturdier.reply
    assert not rig.fake.proposals

    done = await runtime.run(
        _request(text, "run-r1", resume={"answers": {"decision": ["create"]}}), rig.tools, rig.emit
    )
    assert done.interrupt is None and done.proposal_id is not None and len(rig.fake.proposals) == 1
    proposal = rig.fake.proposals[0]
    assert {
        "aws_lambda_function",
        "aws_rds_cluster",
        "aws_rds_cluster_instance",
        "aws_s3_bucket",
        "aws_cloudfront_distribution",
        "aws_apigatewayv2_api",
    } <= _kinds(proposal)
    cluster = next(
        op["component"] for op in proposal["ops"] if op.get("component", {}).get("kind") == "aws_rds_cluster"
    )
    assert cluster["overrides"]["serverlessv2_scaling_configuration"][0]["min_capacity"] == 0.5  # standard
    assert done.report["requirements"]["sizing"]["tier"] == "standard"
    assert done.report["requirements"]["answers"]["budget"] == ["lt50"]


@pytest.mark.asyncio
async def test_cancel_at_review_proposes_nothing() -> None:
    runtime = LangGraphRuntime(ScriptedRouter(_responder), checkpointer=InMemorySaver())
    rig = harness(FakeBackends(repository_result=REPOSITORY))
    text = f"Deploy {REPO} on AWS"
    asked = await runtime.run(_request(text, "run-c1"), rig.tools, rig.emit)
    assert asked.interrupt is not None
    answers = reqs.recommended_answers(
        [
            reqs.BANK[q["id"]]
            if q["id"] in reqs.BANK
            else reqs.Question(
                q["id"],
                q["prompt"],
                tuple(reqs.Option(o["id"], o["label"]) for o in q["options"]),
                recommended=q["recommended"],
            )
            for q in asked.interrupt["questions"]
        ]
    )
    review = await runtime.run(_request(text, "run-c1", resume={"answers": answers}), rig.tools, rig.emit)
    assert review.interrupt is not None
    done = await runtime.run(
        _request(text, "run-c1", resume={"answers": {"decision": ["cancel"]}}), rig.tools, rig.emit
    )
    assert done.proposal_id is None and not rig.fake.proposals
    assert "Cancelled by the person at review" in done.report["review"]["reasons"]


@pytest.mark.asyncio
async def test_earlier_answers_in_the_session_are_not_asked_again() -> None:
    runtime = LangGraphRuntime(ScriptedRouter(_responder), checkpointer=InMemorySaver())
    rig = harness(FakeBackends(repository_result=REPOSITORY))
    questions = [question.as_json() for question in reqs.questionnaire()]
    saved = {"answers": {key: [value] for key, value in LOW.items()}, "questions": questions, "shift": 0}
    outcome = await runtime.run(
        _request(f"Design AWS for {REPO}", "run-s1", context={"requirements": saved}), rig.tools, rig.emit
    )
    # straight to the design review (no questionnaire)
    assert outcome.interrupt is not None and outcome.interrupt.get("stage") == "review"
    assert outcome.report["requirements"]["sizing"]["tier"] == "lean"


@pytest.mark.asyncio
async def test_without_a_checkpointer_the_design_uses_stated_assumptions() -> None:
    rig = harness(FakeBackends(repository_result=REPOSITORY))
    outcome = await LangGraphRuntime(ScriptedRouter(_responder)).run(
        AgentRequest(agent="planner", text=f"Design AWS for {REPO}", architecture="dar"), rig.tools, rig.emit
    )
    assert outcome.interrupt is None and outcome.proposal_id is not None
    assert outcome.report["requirements"]["assumed"] is True
    assert "I assumed" in outcome.reply


def test_resume_checks_choices_against_the_pending_interrupt() -> None:
    pending = reqs.interrupt_payload(reqs.questionnaire(), "Size it")
    payload, text = _choice_payload(pending, LOW, "We ship to the Gulf only")
    assert payload["answers"]["budget"] == ["lt50"] and payload["note"] == "We ship to the Gulf only"
    assert "What monthly AWS budget should it fit: Under $50" in text and text.endswith(
        "Note: We ship to the Gulf only"
    )
    with pytest.raises(AgentInputError) as wrong:
        _choice_payload(pending, {**LOW, "budget": "free"}, None)
    assert wrong.value.code == ERROR_ANSWERS
    with pytest.raises(AgentInputError):
        _choice_payload({"kind": "question", "prompt": "Which?"}, LOW, None)

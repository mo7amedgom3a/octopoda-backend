"""Agent eval harness (A-AG-12): fixed prompts → valid-proposal rate, reviewer acceptance,
routing, tokens, latency and how often the model had to fall back to the deterministic skills.

It runs any ``AgentRuntime`` on the in-memory worlds of the test kit, so it measures the agents'
reasoning, not the database. ``scripts/agents_eval.py`` runs it against the real model router and
writes ``docs/agents-eval.md``; the unit tests run it with the scripted model.
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from app.modules.agents.ports.outbound import AgentRequest, AgentRuntime
from app.modules.agents.testing.fakes import FakeBackends, component, harness

FALLBACK_NODES = frozenset({"model_error", "model_invalid", "budget"})


def _orders() -> FakeBackends:
    return FakeBackends(
        components=[
            component("main", "aws_vpc"),
            component("private-a", "aws_subnet", parent="main"),
            component("orders", "aws_lambda_function", parent="private-a", runtime="python3.13"),
            component("orders-queue", "aws_sqs_queue"),
            component("orders-db", "aws_db_instance", instance_class="db.t3.medium"),
            component("orders-logs", "aws_cloudwatch_log_group"),
        ],
        estimate={
            "totalCents": 41_210,
            "currency": "USD",
            "lines": [{"label": "RDS db.t3.medium", "monthlyCents": 30_000}],
        },
    )


def _with_findings() -> FakeBackends:
    world = _orders()
    world.findings = [
        {
            "ruleId": "CKV_AWS_16",
            "severity": "high",
            "title": "RDS storage is not encrypted",
            "componentId": world.id_of("orders-db"),
        },
        {
            "ruleId": "CKV_AWS_27",
            "severity": "medium",
            "title": "SQS queue is not encrypted",
            "componentId": world.id_of("orders-queue"),
        },
    ]
    return world


def _imported() -> FakeBackends:
    base = _orders()
    return FakeBackends(
        components=[
            *base.components,
            {**component("invoices", "generic", bucket="orders-invoices"), "terraformType": "aws_s3_bucket"},
        ],
        estimate=base.estimate,
    )


@dataclass(frozen=True, slots=True)
class Case:
    name: str
    agent: str
    text: str
    expects_proposal: bool
    expects_plan: tuple[str, ...] = ()  # specialists the planner should route to (subset check)
    world: Callable[[], FakeBackends] = _orders


CASES: tuple[Case, ...] = (
    Case("dlq-queue", "iac", "Add an SQS queue with a dead-letter queue for payments", True),
    Case("db", "iac", "Add a Postgres database for the orders service", True),
    Case(
        "consumer",
        "planner",
        "Add a Lambda that consumes the orders queue and stores invoices in S3",
        True,
        ("iac",),
    ),
    Case(
        "production", "planner", "Make the orders API production-ready for 2k rps", True, ("security", "cost")
    ),
    Case("cost", "cost", "How can we reduce our monthly cost?", True),
    Case("security", "security", "Fix the open security findings", True, world=_with_findings),
    Case("reliability", "advisor", "Check reliability gaps in production", True),
    Case("question", "chat", "What does my architecture contain and what does it cost?", False),
    Case("handoff", "chat", "Add an S3 bucket for invoice PDFs", True, ("iac",)),
    Case("classify", "classifier", "Classify the imported components", True, world=_imported),
)


@dataclass(slots=True)
class CaseResult:
    case: Case
    passed: bool
    proposal: bool
    reviewer_ok: bool | None
    plan: list[str]
    ops: int
    input_tokens: int
    output_tokens: int
    latency_ms: int
    model_calls: int
    fallbacks: int
    error: str | None = None
    problems: list[str] = field(default_factory=list)


@dataclass(slots=True)
class EvalReport:
    runtime: str
    model: str
    results: list[CaseResult]

    @property
    def proposing(self) -> list[CaseResult]:
        return [result for result in self.results if result.case.expects_proposal]

    @property
    def valid_proposal_rate(self) -> float:
        cases = self.proposing
        return sum(1 for item in cases if item.proposal and item.reviewer_ok) / len(cases) if cases else 0.0

    @property
    def reviewer_accept_rate(self) -> float:
        reviewed = [item for item in self.results if item.reviewer_ok is not None]
        return sum(1 for item in reviewed if item.reviewer_ok) / len(reviewed) if reviewed else 0.0

    @property
    def pass_rate(self) -> float:
        return sum(1 for item in self.results if item.passed) / len(self.results) if self.results else 0.0

    def markdown(self) -> str:
        latencies = [item.latency_ms for item in self.results]
        lines = [
            "# Agents eval",
            "",
            f"Runtime `{self.runtime}`, model `{self.model}`, {len(self.results)} cases "
            "(in-memory worlds from `app/modules/agents/testing/eval.py`).",
            "",
            "| Metric | Value | Target |",
            "| --- | --- | --- |",
            f"| Cases passed | {self.pass_rate:.0%} | — |",
            f"| Valid-proposal rate | {self.valid_proposal_rate:.0%} | ≥ 70% (A-AG-06) |",
            f"| Reviewer-accepted rate | {self.reviewer_accept_rate:.0%} | — |",
            f"| Tokens in / out (total) | {sum(i.input_tokens for i in self.results):,} / "
            f"{sum(i.output_tokens for i in self.results):,} | — |",
            f"| Latency p50 / max | {int(statistics.median(latencies)) if latencies else 0} ms / "
            f"{max(latencies) if latencies else 0} ms | — |",
            f"| Model fallbacks | {sum(i.fallbacks for i in self.results)} | 0 |",
            "",
            "| Case | Agent | Pass | Proposal | Reviewer | Plan | Ops | Tokens in/out | Latency | Calls | "
            "Fallbacks | Notes |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for item in self.results:
            notes = "; ".join(item.problems + ([item.error] if item.error else []))
            reviewer = "—" if item.reviewer_ok is None else ("ok" if item.reviewer_ok else "blocked")
            lines.append(
                f"| {item.case.name} | {item.case.agent} | {'✅' if item.passed else '❌'} | "
                f"{'yes' if item.proposal else 'no'} | {reviewer} | {' → '.join(item.plan) or '—'} | "
                f"{item.ops} | {item.input_tokens}/{item.output_tokens} | {item.latency_ms} ms | "
                f"{item.model_calls} | {item.fallbacks} | {notes or ''} |"
            )
        return "\n".join(lines) + "\n"


async def run_case(runtime: AgentRuntime, case: Case) -> CaseResult:
    rig = harness(case.world())
    started = time.monotonic()
    try:
        outcome = await runtime.run(
            AgentRequest(agent=case.agent, text=case.text, architecture="eval-arch"), rig.tools, rig.emit
        )
    except Exception as exc:  # noqa: BLE001 - a crash is a failed case, not a failed eval
        return CaseResult(
            case,
            False,
            False,
            None,
            [],
            0,
            0,
            0,
            int((time.monotonic() - started) * 1000),
            0,
            0,
            error=f"{type(exc).__name__}: {exc}"[:200],
        )
    latency = int((time.monotonic() - started) * 1000)
    review = outcome.report.get("review")
    plan = list(outcome.report.get("plan") or [])
    problems: list[str] = []
    proposal = outcome.proposal_id is not None
    if proposal != case.expects_proposal:
        problems.append("expected a proposal" if case.expects_proposal else "proposed without being asked")
    missing = [step for step in case.expects_plan if step not in plan]
    if missing:
        problems.append(f"plan misses {', '.join(missing)}")
    if not outcome.reply.strip():
        problems.append("empty reply")
    if any(call["denied"] for call in rig.emit.tool_calls):
        problems.append("called a denied tool")
    return CaseResult(
        case=case,
        passed=not problems,
        proposal=proposal,
        reviewer_ok=bool(review.get("ok")) if isinstance(review, dict) else None,
        plan=plan,
        ops=len(rig.fake.proposals[0]["ops"]) if rig.fake.proposals else 0,
        input_tokens=outcome.input_tokens,
        output_tokens=outcome.output_tokens,
        latency_ms=latency,
        model_calls=len(outcome.llm_calls),
        fallbacks=sum(1 for _, node in rig.emit.nodes if node in FALLBACK_NODES),
        problems=problems,
    )


async def run_eval(runtime: AgentRuntime, cases: tuple[Case, ...] = CASES) -> EvalReport:
    return EvalReport(
        runtime=runtime.name,
        model=runtime.model,
        results=[await run_case(runtime, case) for case in cases],
    )


__all__ = ["CASES", "Case", "CaseResult", "EvalReport", "run_case", "run_eval"]

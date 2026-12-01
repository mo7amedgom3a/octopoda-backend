"""``MockRuntime``: the deterministic stand-in for the LangGraph agents (``AGENTS_RUNTIME=mock``).

It implements ``ports.outbound.AgentRuntime`` exactly as the real runtime will, so the studio, the
API, the transcript, tool-call records, WS events, proposals and the accept → version → scan →
PR-comment lifecycle all run end to end today. Only the reasoning is scripted (keyword intents and
rule tables); every action goes through the real, recorded tools.

Agents (backlog A1-A8, A7 later): ``planner`` routes and merges specialists into one proposal;
``chat`` answers and hands change requests to the planner; ``iac``, ``security``, ``cost`` and
``advisor`` can also be called directly; ``reviewer`` is the gate every proposal passes.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable

from app.modules.agents.mock import advisor, cost, iac, security
from app.modules.agents.mock.base import Draft, MockContext, bullet_list, money
from app.modules.agents.mock.intent import Intent, parse
from app.modules.agents.mock.reviewer import describe_cost, finalize
from app.modules.agents.ports.outbound import (
    AgentOutcome,
    AgentRequest,
    AgentSpec,
    AgentTools,
    RunEmitter,
)

MODEL = "mock/rules-v1"

AGENT_SPECS: tuple[AgentSpec, ...] = (
    AgentSpec(
        "planner",
        "A1",
        "Planner",
        "Turns a request into a plan, delegates to specialists and merges their work into one proposal.",
        (
            "get_architecture",
            "validate_changes",
            "get_blast_radius",
            "propose_changes",
            "get_proposal_impact",
        ),
        "plan + one proposal",
    ),
    AgentSpec(
        "chat",
        "A2",
        "Co-pilot",
        "Answers questions about the architecture, its cost and findings; "
        "hands change requests to the planner.",
        ("get_architecture", "get_estimate", "get_findings", "search_knowledge"),
        "answer with sources",
    ),
    AgentSpec(
        "iac",
        "A3",
        "Architect",
        "Writes a .octo patch for the request, compiles and repairs it (≤3), and proposes the change.",
        ("get_architecture", "parse_dsl", "compile_dsl", "validate_changes", "propose_changes"),
        "proposal (ghost diff)",
    ),
    AgentSpec(
        "security",
        "A4",
        "Security",
        "Explains the open findings and proposes fixes for the rule types it knows.",
        ("get_findings", "get_architecture", "validate_changes", "propose_changes"),
        "findings summary + fix proposal",
    ),
    AgentSpec(
        "cost",
        "A5",
        "Cost",
        "Explains the cost drivers and proposes savings (Graviton, log retention) with the delta.",
        ("get_estimate", "get_architecture", "propose_changes", "get_proposal_impact"),
        "cost report + saving proposal",
    ),
    AgentSpec(
        "reviewer",
        "A6",
        "Reviewer",
        "Gate before a proposal reaches you: validation, destructive ops, blast radius (≤3 repair loops).",
        ("validate_changes", "get_blast_radius", "get_proposal_impact"),
        "pass/fail + reasons",
    ),
    AgentSpec(
        "advisor",
        "A8",
        "Reliability advisor",
        "Finds reliability gaps (dead-letter queues, Multi-AZ, backups, single-AZ networks).",
        ("get_architecture", "search_knowledge", "propose_changes"),
        "advice + proposal",
    ),
)

Specialist = Callable[[MockContext, Intent], Awaitable[Draft]]


async def _iac(ctx: MockContext, intent: Intent) -> Draft:
    return await iac.generate(ctx, intent)


async def _security(ctx: MockContext, intent: Intent) -> Draft:
    return await security.analyze(ctx)


async def _cost(ctx: MockContext, intent: Intent) -> Draft:
    return await cost.analyze(ctx)


async def _advisor(ctx: MockContext, intent: Intent) -> Draft:
    return await advisor.analyze(ctx, production=intent.production or intent.reliability)


SPECIALISTS: dict[str, Specialist] = {
    "iac": _iac,
    "security": _security,
    "cost": _cost,
    "advisor": _advisor,
}
NAMES = {spec.kind: spec.name for spec in AGENT_SPECS}


class MockRuntime:
    name = "mock"
    model = MODEL

    def agents(self) -> tuple[AgentSpec, ...]:
        return AGENT_SPECS

    async def run(self, request: AgentRequest, tools: AgentTools, emit: RunEmitter) -> AgentOutcome:
        ctx = MockContext(request=request, tools=tools, emit=emit)
        intent = parse(request.text)
        if request.agent == "chat":
            proposal = await chat(ctx, intent)
        elif request.agent == "planner":
            proposal = await plan_and_propose(ctx, intent, steps=route(intent))
        elif request.agent == "reviewer":
            proposal = await review_only(ctx)
        else:
            proposal = await plan_and_propose(ctx, intent, steps=[request.agent], lead=request.agent)
        reply = "".join(ctx.reply).strip()
        return AgentOutcome(reply=reply, proposal_id=proposal, sources=ctx.sources, report=ctx.report)


def route(intent: Intent) -> list[str]:
    """The planner's routing table."""
    steps: list[str] = []
    if intent.builds:
        steps.append("iac")
    if intent.security or intent.production:
        steps.append("security")
    if intent.cost or intent.production:
        steps.append("cost")
    if intent.reliability or intent.production:
        steps.append("advisor")
    return steps or ["iac"]


async def plan_and_propose(
    ctx: MockContext, intent: Intent, *, steps: list[str], lead: str = "planner"
) -> str | None:
    await ctx.step("plan", lead, steps=steps)
    if lead == "planner":
        await ctx.say("Plan: " + " → ".join(NAMES[step] for step in steps) + " → Reviewer.\n\n")
    drafts: list[Draft] = []
    for step in steps:
        if lead == "planner":
            await ctx.step("delegate", "planner", to=step)
        drafts.append(await SPECIALISTS[step](ctx, intent))
    ctx.report["plan"] = steps
    ctx.report["agents"] = {draft.agent: draft.data for draft in drafts if draft.data}
    title = _title(lead, intent, drafts)
    proposal = await finalize(ctx, drafts, title=title, agent=lead)
    await ctx.say(_summary(drafts, proposal, ctx))
    return proposal


async def chat(ctx: MockContext, intent: Intent) -> str | None:
    if intent.change and not intent.question:
        await ctx.step("handoff", "chat", to="planner")
        await ctx.say("That is a change request, so I am handing it to the planner.\n\n")
        return await plan_and_propose(ctx, intent, steps=route(intent))
    graph = await ctx.graph()
    components = [item for item in graph.get("components", []) if not item.get("ownedById")]
    kinds = Counter(_label(item["kind"]) for item in components)
    breakdown = ", ".join(f"{count} {kind}" for kind, count in kinds.most_common(6))
    revision = graph.get("revision", 0)
    parts = [
        f"`{ctx.request.architecture}` has {len(components)} components at revision {revision}"
        + (f": {breakdown}" if breakdown else ".")
        + "\n"
    ]
    if intent.cost:
        estimate = await ctx.call("get_estimate")
        if estimate.get("totalCents") is not None:
            top = ", ".join(
                f"{line['label']} {money(line['monthlyCents'])}" for line in estimate.get("lines", [])[:3]
            )
            parts.append(
                f"\nThe latest estimate is **{money(estimate['totalCents'])}/month**. Biggest lines: {top}.\n"
            )
        else:
            parts.append("\nThere is no cost estimate yet; a scan prices the latest version.\n")
    if intent.security:
        found = await ctx.call("get_findings")
        levels = Counter(item.get("severity") for item in found.get("findings", []))
        summary = ", ".join(
            f"{levels[level]} {level}" for level in security.SEVERITY_ORDER if levels.get(level)
        )
        parts.append(f"\nOpen findings: {summary or 'none on the latest scanned version'}.\n")
    passages = (await ctx.call("search_knowledge", query=ctx.request.text, limit=2)).get("passages", [])
    for passage in passages:
        ctx.sources.append({"title": passage["title"], "url": passage["url"]})
    if passages:
        top = passages[0]
        parts.append(f"\nFrom AWS guidance: {top['snippet']} ([{top['title']}]({top['url']}))\n")
    parts.append("\nAsk me to change something and I will prepare a proposal for you to review.")
    await ctx.say("".join(parts))
    return None


async def review_only(ctx: MockContext) -> str | None:
    proposal = ctx.request.context.get("proposalId")
    if not proposal:
        await ctx.say(
            "The reviewer gates every proposal the other agents make. Pass a proposal to review its impact."
        )
        return None
    impact = await ctx.call("get_proposal_impact", proposalId=str(proposal))
    if "deltaCents" in impact:
        ctx.report["cost"] = {key: impact[key] for key in ("currentCents", "proposedCents", "deltaCents")}
    await ctx.say(
        "Reviewed the proposal against the current head. "
        + (describe_cost(ctx.report) or "No cost impact available.")
    )
    return None


def _summary(drafts: list[Draft], proposal: str | None, ctx: MockContext) -> str:
    lines: list[str] = []
    for draft in drafts:
        data = draft.data
        if draft.agent == "security" and data.get("bySeverity"):
            counts = ", ".join(f"{n} {level}" for level, n in data["bySeverity"].items() if n)
            lines.append(f"**Security:** {data['findings']} open findings ({counts}).")
        if draft.agent == "cost" and data.get("totalCents") is not None:
            drivers = "; ".join(data.get("drivers", [])[:3])
            lines.append(f"**Cost:** {money(data['totalCents'])}/month. Top drivers: {drivers or 'n/a'}.")
    notes = ctx.report.get("notes", [])
    review = ctx.report.get("review") or {}
    if proposal:
        lines.append(f"\nI prepared **one proposal** with {ctx.report.get('ops', 0)} change(s):")
        lines.append(bullet_list(notes))
        if cost_line := describe_cost(ctx.report):
            lines.append(f"\n{cost_line}")
        dropped = review.get("dropped") or []
        if dropped:
            lines.append("\nThe reviewer removed changes that did not validate:")
            lines.append(bullet_list(dropped[:5]))
        lines.append("\nThe reviewer passed it. Nothing changes until you accept it in the studio.")
    elif review and not review.get("ok"):
        lines.append("\nThe reviewer blocked the change:")
        lines.append(bullet_list(review.get("reasons", [])[:5]))
    else:
        lines.append("\nNo change is needed for this request.")
    advice = ctx.report.get("advice", [])
    if advice:
        lines.append("\nAlso worth a look:")
        lines.append(bullet_list(advice[:6]))
    return "\n".join(lines).strip()


def _title(lead: str, intent: Intent, drafts: list[Draft]) -> str:
    if lead == "planner":
        text = intent.text.strip().rstrip(".")
        return f"Agent: {text[:180]}"
    return {
        "iac": f"Architect: {intent.text.strip()[:170]}",
        "security": "Security fixes from open findings",
        "cost": "Cost savings",
        "advisor": "Reliability improvements",
    }.get(lead, "Agent proposal")


def _label(kind: str) -> str:
    return kind.removeprefix("aws_").replace("_", " ")


__all__ = ["AGENT_SPECS", "MODEL", "MockRuntime", "route"]

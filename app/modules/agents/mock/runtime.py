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

from collections.abc import Awaitable, Callable

from app.modules.agents.application import requirements as reqs
from app.modules.agents.application.catalog import AGENT_SPECS, NAMES, proposal_title, route
from app.modules.agents.application.skills import advisor, assess, classifier, cost, iac, security, tf_plan
from app.modules.agents.application.skills.answers import describe, review_only, summary_text
from app.modules.agents.application.skills.base import Draft, SkillContext
from app.modules.agents.application.skills.intent import Intent, parse
from app.modules.agents.application.skills.reviewer import finalize
from app.modules.agents.ports.outbound import (
    AgentOutcome,
    AgentRequest,
    AgentSpec,
    AgentTools,
    RunEmitter,
)

MODEL = "mock/rules-v1"

Specialist = Callable[[SkillContext, Intent], Awaitable[Draft]]


async def _iac(ctx: SkillContext, intent: Intent) -> Draft:
    return await iac.generate(ctx, intent)


async def _security(ctx: SkillContext, intent: Intent) -> Draft:
    return await security.analyze(ctx)


async def _cost(ctx: SkillContext, intent: Intent) -> Draft:
    return await cost.analyze(ctx)


async def _advisor(ctx: SkillContext, intent: Intent) -> Draft:
    return await advisor.analyze(ctx, production=intent.production or intent.reliability)


async def _classifier(ctx: SkillContext, intent: Intent) -> Draft:
    return await classifier.classify(ctx)


SPECIALISTS: dict[str, Specialist] = {
    "classifier": _classifier,
    "iac": _iac,
    "security": _security,
    "cost": _cost,
    "advisor": _advisor,
}


async def _assess(ctx: SkillContext) -> None:
    proposal = (ctx.request.context or {}).get("proposalId")
    if not proposal:
        await ctx.say("Pass a proposal to assess.")
        return
    report = await assess.assess(ctx, str(proposal))
    await ctx.say(assess.describe(report))


class MockRuntime:
    name = "mock"
    model = MODEL

    def agents(self) -> tuple[AgentSpec, ...]:
        return AGENT_SPECS

    async def run(self, request: AgentRequest, tools: AgentTools, emit: RunEmitter) -> AgentOutcome:
        ctx = SkillContext(request=request, tools=tools, emit=emit)
        intent = parse(request.text)
        if request.agent == "chat":
            proposal = await chat(ctx, intent)
        elif request.agent == "planner":
            proposal = await plan_and_propose(ctx, intent, steps=route(intent))
        elif request.agent == "reviewer":
            proposal = await review_only(ctx)
        elif request.agent == assess.AGENT:
            await _assess(ctx)  # report only (repository onboarding)
            proposal = None
        elif request.agent == tf_plan.AGENT:
            await tf_plan.plan(ctx)  # the baseline plan, saved as a draft (no proposal)
            proposal = None
        else:
            proposal = await plan_and_propose(ctx, intent, steps=[request.agent], lead=request.agent)
        reply = "".join(ctx.reply).strip()
        return AgentOutcome(reply=reply, proposal_id=proposal, sources=ctx.sources, report=ctx.report)


async def plan_and_propose(
    ctx: SkillContext, intent: Intent, *, steps: list[str], lead: str = "planner"
) -> str | None:
    await ctx.step("plan", lead, steps=steps)
    if lead == "planner":
        await ctx.say("Plan: " + " → ".join(NAMES[step] for step in steps) + " → Reviewer.\n\n")
    if intent.repository_url is not None and "iac" in steps and not ctx.report.get("requirements"):
        await reqs.assume(ctx)
    drafts: list[Draft] = []
    for step in steps:
        if lead == "planner":
            await ctx.step("delegate", "planner", to=step)
        drafts.append(await SPECIALISTS[step](ctx, intent))
    ctx.report["plan"] = steps
    ctx.report["agents"] = {draft.agent: draft.data for draft in drafts if draft.data}
    title = proposal_title(lead, intent.text)
    proposal = await finalize(ctx, drafts, title=title, agent=lead)
    if proposal is not None:
        reqs.record_budget_fit(ctx.report)
    await ctx.say(summary_text(drafts, proposal, ctx.report))
    return proposal


async def chat(ctx: SkillContext, intent: Intent) -> str | None:
    if intent.change and not intent.question:
        await ctx.step("handoff", "chat", to="planner")
        await ctx.say("That is a change request, so I am handing it to the planner.\n\n")
        return await plan_and_propose(ctx, intent, steps=route(intent))
    await describe(ctx, intent)
    return None


__all__ = ["AGENT_SPECS", "MODEL", "MockRuntime", "route"]

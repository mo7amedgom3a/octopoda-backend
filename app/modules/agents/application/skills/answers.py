"""Deterministic answers: the chat description, the reviewer-only report and the run summary.

The mock runtime says these verbatim; the LangGraph runtime gives them to the model as facts and
falls back to them when the model is unavailable or the run is out of budget.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from app.modules.agents.application.skills import security
from app.modules.agents.application.skills.base import Draft, SkillContext, bullet_list, money
from app.modules.agents.application.skills.intent import Intent
from app.modules.agents.application.skills.reviewer import describe_cost


async def describe(ctx: SkillContext, intent: Intent) -> None:
    """Answer a question about the architecture from the tools (no proposal)."""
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


async def review_only(ctx: SkillContext) -> str | None:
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


def summary_text(drafts: list[Draft], proposal: str | None, report: dict[str, Any]) -> str:
    lines: list[str] = []
    for draft in drafts:
        data = draft.data
        if draft.agent == "security" and data.get("bySeverity"):
            counts = ", ".join(f"{n} {level}" for level, n in data["bySeverity"].items() if n)
            lines.append(f"**Security:** {data['findings']} open findings ({counts}).")
        if draft.agent == "cost" and data.get("totalCents") is not None:
            drivers = "; ".join(data.get("drivers", [])[:3])
            lines.append(f"**Cost:** {money(data['totalCents'])}/month. Top drivers: {drivers or 'n/a'}.")
    notes = report.get("notes", [])
    review = report.get("review") or {}
    if proposal:
        lines.append(f"\nI prepared **one proposal** with {report.get('ops', 0)} change(s):")
        lines.append(bullet_list(notes))
        if cost_line := describe_cost(report):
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
    advice = report.get("advice", [])
    if advice:
        lines.append("\nAlso worth a look:")
        lines.append(bullet_list(advice[:6]))
    return "\n".join(lines).strip()


def _label(kind: str) -> str:
    return kind.removeprefix("aws_").replace("_", " ")


__all__ = ["describe", "review_only", "summary_text"]

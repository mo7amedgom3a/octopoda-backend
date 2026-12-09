"""Assess a proposal before anyone accepts it: security, cost, reliability, review (report only).

Used by repository onboarding: an import (or a designed) proposal is assessed as the architecture it
*would* become. The head and the proposal are scanned in the sandbox (what it introduces); then the
run's context is pointed at the proposal's graph and findings, so the existing specialists (A4
security, A5 cost, A8 reliability) reason about that graph. Their drafts are read for notes and
advice only: an assessment never proposes anything.
"""

from __future__ import annotations

from typing import Any

from app.modules.agents.application.skills import advisor, cost, scan, security
from app.modules.agents.application.skills.base import Draft, SkillContext, money

AGENT = "assess"
MAX_ITEMS = 8


async def assess(ctx: SkillContext, proposal_id: str) -> dict[str, Any]:
    await ctx.step("plan", AGENT, proposalId=proposal_id)
    head_findings, _head_summary = await scan.current_findings(ctx, AGENT)
    scanned = await scan.proposal_findings(ctx, proposal_id, AGENT)
    preview = await ctx.call("get_proposal_architecture", proposalId=proposal_id)
    if "error" in preview:
        return {"error": preview["error"]}
    # From here on the specialists see the architecture the proposal produces.
    ctx._graph = preview
    if isinstance(scanned, str):
        security_part: dict[str, Any] = {"skipped": scanned}
        ctx._scan = ([], {"source": "none", "skipped": scanned, "findings": 0, "bySeverity": {}})
    else:
        findings, summary = scanned
        ctx._scan = (findings, summary)
        known = {scan._key(item) for item in head_findings}
        introduced = [item for item in findings if scan._key(item) not in known]
        security_part = {
            "bySeverity": summary["bySeverity"],
            "findings": summary["findings"],
            "introduced": [scan._brief(item) for item in scan._ranked(introduced)][:MAX_ITEMS],
            "blocking": sum(1 for item in introduced if item.get("severity") in scan.BLOCKING),
        }
    security_draft = await security.analyze(ctx)
    security_part["fixes"] = list(security_draft.notes)[:MAX_ITEMS]
    impact = await ctx.call("get_proposal_impact", proposalId=proposal_id)
    cost_draft = await cost.analyze(ctx)
    reliability = await advisor.analyze(ctx)
    components = preview.get("components") or []
    report = {
        "proposalId": proposal_id,
        "components": len(components),
        "kinds": _kinds(components),
        "security": security_part,
        "cost": _cost(impact, cost_draft),
        "reliability": {
            "fixes": list(reliability.notes)[:MAX_ITEMS],
            "advice": [item for item in reliability.advice if not item.startswith("Sandbox")][:MAX_ITEMS],
        },
    }
    report["review"] = review(report)
    ctx.report["assessment"] = report
    return report


def _kinds(components: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in components:
        kind = str(item.get("kind") or "?")
        counts[kind] = counts.get(kind, 0) + 1
    return dict(sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[:12])


def _cost(impact: dict[str, Any], draft: Draft) -> dict[str, Any]:
    part: dict[str, Any] = {
        key: impact[key]
        for key in ("currentCents", "proposedCents", "deltaCents", "currency")
        if key in impact
    }
    part["levers"] = list(draft.notes)[:MAX_ITEMS]
    # The head's estimate is not this proposal's: drop its "price it first" note.
    part["advice"] = [item for item in draft.advice if not item.startswith("No cost estimate")][:MAX_ITEMS]
    if "proposedCents" not in part:
        part["unavailable"] = True
    return part


def review(report: dict[str, Any]) -> dict[str, Any]:
    """``blocked`` (critical/high introduced), ``attention`` (gaps worth fixing) or ``ok``."""
    notes: list[str] = []
    security_part = report.get("security") or {}
    blocking = int(security_part.get("blocking") or 0)
    if blocking:
        notes.append(f"Introduces {blocking} critical/high security finding(s).")
    if security_part.get("skipped"):
        notes.append(f"Security scan skipped: {security_part['skipped']}.")
    reliability = report.get("reliability") or {}
    if reliability.get("fixes"):
        notes.append(f"{len(reliability['fixes'])} reliability gap(s) with a known fix.")
    levers = (report.get("cost") or {}).get("levers") or []
    if levers:
        notes.append(f"{len(levers)} cost lever(s) available.")
    proposed = (report.get("cost") or {}).get("proposedCents")
    if isinstance(proposed, int):
        notes.append(f"About {money(proposed)}/month once applied.")
    medium = int((security_part.get("bySeverity") or {}).get("medium") or 0)
    verdict = "blocked" if blocking else ("attention" if reliability.get("fixes") or medium else "ok")
    return {"verdict": verdict, "notes": notes}


def describe(report: dict[str, Any]) -> str:
    """The assessment as a short markdown reply."""
    if "error" in report:
        return f"I could not assess the proposal: {report['error'].get('message', 'unknown error')}."
    verdict = report["review"]["verdict"]
    head = {"ok": "Looks good", "attention": "Worth a look", "blocked": "Blocked"}[verdict]
    lines = [f"**Assessment: {head}** ({report['components']} components)."]
    lines += [f"- {note}" for note in report["review"]["notes"]]
    security_part = report["security"]
    for item in security_part.get("introduced") or []:
        lines.append(f"- Security: {item}")
    for item in (report["reliability"].get("fixes") or [])[:3]:
        lines.append(f"- Reliability: {item}")
    for item in (report["cost"].get("levers") or [])[:3]:
        lines.append(f"- Cost: {item}")
    return "\n".join(lines)


__all__ = ["AGENT", "assess", "describe", "review"]

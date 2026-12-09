"""A6 reviewer gate and the single finalize step every proposing agent goes through.

The review is deterministic and real: warehouse dry-run validation, destructive ops without an
explicit request, an over-broad change (op count / blast radius). Validation issues that point at
an op (``/ops/{i}``) are repaired by dropping those ops, at most three loops.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.modules.agents.application.skills.base import Draft, SkillContext, money

AGENT = "reviewer"
MAX_LOOPS = 3
MAX_OPS = 150
MAX_BLAST = 40
_OP_PATH = re.compile(r"^/ops/(\d+)")


@dataclass(slots=True)
class Review:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    bad_ops: set[int] = field(default_factory=set)
    blast: int = 0


async def review(ctx: SkillContext, ops: list[dict[str, Any]], *, destructive_ok: bool) -> Review:
    await ctx.step("validate", AGENT, ops=len(ops))
    result = await ctx.call("validate_changes", ops=ops)
    reasons: list[str] = []
    bad: set[int] = set()
    if "error" in result:
        return Review(False, [result["error"].get("message", "validation failed")])
    for issue in result.get("issues", []):
        if issue.get("blocking", True) is False:
            continue
        reasons.append(f"{issue.get('code')}: {issue.get('message')}")
        if match := _OP_PATH.match(str(issue.get("path") or "")):
            bad.add(int(match.group(1)))
    if not result.get("ok", False) and not reasons:
        reasons.append("The warehouse rejected the change")
    removals = [index for index, op in enumerate(ops) if str(op.get("op", "")).endswith(".remove")]
    if removals and not destructive_ok:
        reasons.append(f"{len(removals)} removal(s) were not requested")
        bad |= set(removals)
    if len(ops) > MAX_OPS:
        reasons.append(f"Over-broad: {len(ops)} ops (max {MAX_OPS})")
    targets = sorted({str(op["targetId"]) for op in ops if op.get("targetId")})
    blast = 0
    if targets:
        radius = await ctx.call("get_blast_radius", componentIds=targets)
        blast = int(radius.get("count", 0))
        if blast > MAX_BLAST:
            reasons.append(f"Over-broad: touches {blast} components")
    return Review(not reasons, reasons, bad, blast)


async def gate(ctx: SkillContext, drafts: list[Draft]) -> list[dict[str, Any]]:
    """Merge drafts → review (repair ≤3). Fills ``report.notes/advice/review``; returns the ops
    that passed (empty when there is nothing to propose or the reviewer blocked the change)."""
    pairs = merge(drafts)
    general = [note for draft in drafts if not draft.op_notes for note in draft.notes]
    ctx.report["notes"] = general + _unique([note for _, note in pairs if note])
    ctx.report["advice"] = [item for draft in drafts for item in draft.advice]
    if not pairs:
        return []
    destructive_ok = any(draft.destructive for draft in drafts)
    verdict = Review(False)
    dropped: list[str] = []
    for loop in range(1, MAX_LOOPS + 1):
        verdict = await review(ctx, [op for op, _ in pairs], destructive_ok=destructive_ok)
        if verdict.ok or not verdict.bad_ops:
            break
        await ctx.step(
            "repair", AGENT, loop=loop, dropped=sorted(verdict.bad_ops), reasons=verdict.reasons[:5]
        )
        dropped += [f"{note or 'change'} — {reason}" for (_, note), reason in _blame(pairs, verdict)]
        pairs = [pair for index, pair in enumerate(pairs) if index not in verdict.bad_ops]
        if not pairs:
            break
    ctx.report["notes"] = general + _unique([note for _, note in pairs if note])
    ctx.report["review"] = {
        "ok": verdict.ok and bool(pairs),
        "reasons": verdict.reasons,
        "blastRadius": verdict.blast,
        "dropped": _unique(dropped),
    }
    if not verdict.ok:
        return []
    return [op for op, _ in pairs]


#: The warehouse refuses a proposal whose base is stale *and* overlaps edits made since.
STALE_REVISION = "OCTO_WH_409_STALE_REVISION"


async def submit(
    ctx: SkillContext, drafts: list[Draft], ops: list[dict[str, Any]], *, title: str, agent: str
) -> str | None:
    """Propose once (the run's only write), then price it. Returns the proposal id."""
    if not ops:
        return None
    base = next((draft.base_revision for draft in drafts if draft.base_revision is not None), None)
    if base is None:
        base = int((await ctx.graph()).get("revision", 0))
    rationale = "\n".join(f"- {note}" for note in ctx.report.get("notes", [])) or title
    await ctx.step("finalize", agent, ops=len(ops))
    created = await ctx.call(
        "propose_changes", title=title[:200], rationale=rationale, ops=ops, baseRevision=base
    )
    if "error" in created:
        error = created["error"]
        if error.get("code") == STALE_REVISION:
            details = error.get("details") or {}
            ctx.report["sync"] = {
                **(ctx.report.get("sync") or {}),
                "state": "conflict",
                "fromRevision": base,
                "toRevision": details.get("currentRevision"),
                "paths": list(details.get("paths") or [])[:20],
            }
        review = ctx.report.setdefault("review", {"ok": False, "reasons": []})
        review.setdefault("reasons", []).append(error.get("message", "proposal failed"))
        review["ok"] = False
        return None
    sync = ctx.report.get("sync") or {}
    if sync.get("state") == "moved":
        # The warehouse carried the change onto the new head (nothing it touches had changed).
        sync["state"] = "rebased"
    elif sync.get("state") == "conflict":
        sync["state"] = "redesigned"  # the run designed again on the new head, and that one landed
    proposal_id = str(created["proposalId"])
    impact = await ctx.call("get_proposal_impact", proposalId=proposal_id)
    if "deltaCents" in impact:
        ctx.report["cost"] = {
            "currentCents": impact["currentCents"],
            "proposedCents": impact["proposedCents"],
            "deltaCents": impact["deltaCents"],
        }
    code = await ctx.call("diff_terraform", proposalId=proposal_id)
    if "changes" in code:
        changes = list(code["changes"])
        ctx.report["terraform"] = {
            "files": len(changes),
            "added": sum(int(item.get("added", 0)) for item in changes),
            "removed": sum(int(item.get("removed", 0)) for item in changes),
            "changes": changes[:50],
        }
    ctx.report["title"] = title[:200]
    ctx.report["ops"] = len(ops)
    return proposal_id


async def finalize(ctx: SkillContext, drafts: list[Draft], *, title: str, agent: str) -> str | None:
    """Merge drafts → review (repair ≤3) → propose once → cost impact. Returns the proposal id."""
    return await submit(ctx, drafts, await gate(ctx, drafts), title=title, agent=agent)


def removals(ops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [op for op in ops if str(op.get("op", "")).endswith(".remove")]


def merge(drafts: list[Draft]) -> list[tuple[dict[str, Any], str | None]]:
    """Concatenate (op, note) pairs; the first update of a (target, path) wins, duplicate adds
    are dropped."""
    merged: list[tuple[dict[str, Any], str | None]] = []
    seen: set[tuple[str, str]] = set()
    for draft in drafts:
        for index, op in enumerate(draft.ops):
            if op.get("op") == "component.update":
                key = (str(op.get("targetId")), str(op.get("path")))
            elif op.get("op") == "component.add":
                key = ("add", str(op.get("component", {}).get("handle")))
            else:
                key = ("", repr(sorted(op.items(), key=lambda item: item[0])))
            if key in seen:
                continue
            seen.add(key)
            merged.append((op, draft.op_notes.get(index)))
    return merged


def _blame(
    pairs: list[tuple[dict[str, Any], str | None]], verdict: Review
) -> list[tuple[tuple[dict[str, Any], str | None], str]]:
    reason = verdict.reasons[0] if verdict.reasons else "rejected"
    return [(pairs[index], reason) for index in sorted(verdict.bad_ops) if index < len(pairs)]


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def describe_cost(report: dict[str, Any]) -> str:
    cost = report.get("cost")
    if not cost:
        return ""
    delta = int(cost["deltaCents"])
    sign = "+" if delta > 0 else ""
    return (
        f"Monthly cost {money(cost['currentCents'])} → {money(cost['proposedCents'])} ({sign}{money(delta)})."
    )

"""Repository-sync report: component diff, verdict and the PR-comment markdown (all pure).

The same markdown is what the GitHub App will post on a pull request (phase 2); today it is served
by ``GET /v1/git/syncs/{id}/comment`` (one sync) and ``GET /v1/architectures/{a}/pr-comment``
(a version range). It contains handles, counts and rule titles only — never plan values, secrets or
account ids (the importer already sanitized the plan).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

SEVERITIES = ("critical", "high", "medium", "low", "info")
MARKER = "<!-- octopoda:repo-sync -->"
RANGE_MARKER = "<!-- octopoda:version-range -->"
MAX_HANDLES = 8
MAX_NEW_ROWS = 10
MAX_FIXED_ROWS = 5


def component_diff(head: Sequence[Any], proposed: Sequence[Any]) -> dict[str, list[str]]:
    """Diff by handle. ``head``/``proposed`` items have ``handle``, ``kind`` and ``overrides``."""
    before = {node.handle: node for node in head}
    after = {node.handle: node for node in proposed}
    changed = [
        handle
        for handle in sorted(before.keys() & after.keys())
        if before[handle].kind != after[handle].kind
        or _canon(before[handle].overrides) != _canon(after[handle].overrides)
    ]
    return {
        "added": sorted(after.keys() - before.keys()),
        "changed": changed,
        "removed": sorted(before.keys() - after.keys()),
    }


def verdict(report: dict[str, Any]) -> str:
    """``fail``: no plan or no import. ``warn``: critical/high findings, generic types or a degraded
    scan. ``pass`` otherwise."""
    if report.get("status") == "failed":
        return "fail"
    findings = (report.get("findings") or {}).get("summary") or {}
    imported = report.get("import") or {}
    if (
        findings.get("critical", 0)
        or findings.get("high", 0)
        or imported.get("unmapped")
        or (report.get("findings") or {}).get("status") not in (None, "passed")
    ):
        return "warn"
    return "pass"


def render_comment(report: dict[str, Any], *, architecture: str, links: dict[str, str] | None = None) -> str:
    icon = {"pass": "✅", "warn": "⚠️", "fail": "❌"}.get(str(report.get("verdict")), "•")
    repo = report.get("repository") or {}
    lines = [
        MARKER,
        f"### {icon} Octopoda · `{architecture}`",
        "",
        f"`{repo.get('fullName', '?')}` @ `{repo.get('branch', '?')}` · "
        f"commit `{str(repo.get('commitSha', ''))[:12]}`",
        "",
        *_status_lines(report),
        *_plan_lines(report),
        *_import_lines(report),
        *_diff_lines(report),
        *_cost_lines(report),
        *_findings_lines(report),
    ]
    agent = report.get("agent") or {}
    if agent:
        lines += ["", *_agent_lines(agent)]
    fix = report.get("fixPr") or {}
    if fix:
        lines += ["", *_fix_lines(fix)]
    applied = report.get("autoApply") or {}
    if applied.get("status") and applied.get("status") != "off":
        lines += ["", *_auto_apply_lines(applied)]
    if links:
        lines += ["", " · ".join(f"[{label}]({url})" for label, url in links.items())]
    return "\n".join(lines).rstrip() + "\n"


def _auto_apply_lines(applied: dict[str, Any]) -> list[str]:
    status = applied.get("status")
    if status == "applied":
        versions = ", ".join(f"`{item}`" for item in applied.get("versions") or []) or "no new version"
        return [
            f"**Applied** automatically ({versions}): the change was clean and touched nothing "
            "changed on the platform since the last sync."
        ]
    reason = str(applied.get("reason") or "")
    if status == "conflict":
        paths = ", ".join(f"`{path}`" for path in (applied.get("paths") or [])[:8])
        return [
            "**Conflict**: this change overlaps platform edits not yet in git"
            f"{f' ({paths})' if paths else ''}. "
            "Resolve it on the platform (accept or reject the proposal) or in git."
        ]
    return [f"**Waiting for review**: not applied automatically ({reason}). A person accepts the proposal."]


def _status_lines(report: dict[str, Any]) -> list[str]:
    if report.get("status") != "failed":
        return []
    error = report.get("error") or {}
    return [
        f"**Sync failed** at `{error.get('step', '?')}`: {error.get('message', 'unknown error')}",
        "",
    ]


def _plan_lines(report: dict[str, Any]) -> list[str]:
    plan = report.get("plan") or {}
    if plan.get("summary"):
        counts = plan["summary"]
        return [f"**Plan** +{counts.get('add', 0)} ~{counts.get('change', 0)} -{counts.get('destroy', 0)}"]
    if plan.get("error"):
        return [f"**Plan** unavailable — {plan['error'].get('message', 'plan failed')[:300]}"]
    return []


def _import_lines(report: dict[str, Any]) -> list[str]:
    imported = report.get("import") or {}
    if not imported:
        return []
    coverage = imported.get("coverage") or {}
    generic = (
        f", {len(imported['unmapped'])} generic ({', '.join(imported['unmapped'])})"
        if imported.get("unmapped")
        else ""
    )
    proposal = f" · proposal `{imported['proposalId']}`" if imported.get("proposalId") else ""
    return [f"**Import** {coverage.get('supported', 0)}/{coverage.get('total', 0)} mapped{generic}{proposal}"]


def _diff_lines(report: dict[str, Any]) -> list[str]:
    diff = report.get("diff")
    if not diff:
        return []
    lines = ["", "| Components | Count | |", "| --- | ---: | --- |"]
    for label, key in (("Added", "added"), ("Changed", "changed"), ("Removed", "removed")):
        handles = diff.get(key) or []
        shown = ", ".join(f"`{handle}`" for handle in handles[:MAX_HANDLES])
        if len(handles) > MAX_HANDLES:
            shown += " …"
        lines.append(f"| {label} | {len(handles)} | {shown} |")
    return lines


def _cost_lines(report: dict[str, Any]) -> list[str]:
    cost = report.get("cost")
    if not cost:
        return []
    delta = int(cost.get("deltaCents", 0))
    sign = "+" if delta > 0 else ""
    return [
        "",
        f"**Cost** {_money(cost.get('currentCents', 0))} → {_money(cost.get('proposedCents', 0))} "
        f"/ month ({sign}{_money(delta)})",
    ]


def _findings_lines(report: dict[str, Any]) -> list[str]:
    findings = report.get("findings") or {}
    if not findings:
        return []
    summary = findings.get("summary") or {}
    counts = " · ".join(f"{summary.get(level, 0)} {level}" for level in SEVERITIES if summary.get(level))
    lines = ["", f"**Findings** {summary.get('total', 0)} ({counts or 'none'})"]
    top = findings.get("top") or []
    if not top:
        return lines
    lines += ["", "| Severity | Rule | Where |", "| --- | --- | --- |"]
    for item in top[:5]:
        where = f"{item.get('file') or ''}:{item.get('line') or ''}".strip(":")
        lines.append(
            f"| {item.get('severity')} | `{item.get('ruleId')}` {str(item.get('title', ''))[:80]} | {where} |"
        )
    return lines


def _agent_lines(agent: dict[str, Any]) -> list[str]:
    status = str(agent.get("status", ""))
    changes = agent.get("filesChanged") or []
    if status == "fixed":
        shown = ", ".join(
            f"`{item.get('path')}` (+{item.get('added', 0)}/-{item.get('removed', 0)})"
            for item in changes[:MAX_HANDLES]
        )
        return [f"**Agent** fixed the plan in {len(changes)} file(s): {shown}"]
    if status == "clean":
        return ["**Agent** checked the checkout: the plan already runs."]
    if status == "failed":
        return ["**Agent** could not make the plan run; see the failure below."]
    if status == "skipped":
        return [f"**Agent** skipped — {agent.get('summary') or 'no model configured'}".rstrip()]
    return []


def _fix_lines(fix: dict[str, Any]) -> list[str]:
    if fix.get("opened") and fix.get("url"):
        return [
            f"**Fix PR** [#{fix.get('number')}]({fix['url']}) on `{fix.get('branch')}` — review and merge."
        ]
    if fix.get("reason"):
        return [f"**Fix PR** not opened — {fix['reason'][:200]}"]
    return []


FIX_PR_MARKER = "<!-- octopoda:repo-fix -->"
MAX_FIX_FILES = 20


def render_fix_pr(report: dict[str, Any], *, architecture: str, changes: Sequence[dict[str, Any]]) -> str:
    """The body of the pull request that carries the analyst's corrections."""
    repo = report.get("repository") or {}
    lines = [
        FIX_PR_MARKER,
        f"### Octopoda · `{architecture}` · Terraform fix",
        "",
        f"`{repo.get('fullName', '?')}` @ `{repo.get('branch', '?')}` · "
        f"commit `{str(repo.get('commitSha', ''))[:12]}`",
        "",
        "Octopoda's repository analyst read this checkout in a sandbox and ran a credential-free "
        "`tofu plan`. It failed, so the fixer made the smallest change that lets the same plan run.",
        "",
        "| File | Change |",
        "| --- | --- |",
    ]
    for item in changes[:MAX_FIX_FILES]:
        lines.append(
            f"| `{item.get('path')}` | +{item.get('added', 0)} / -{item.get('removed', 0)} "
            f"({item.get('status', 'modified')}) |"
        )
    if len(changes) > MAX_FIX_FILES:
        lines.append(f"| … {len(changes) - MAX_FIX_FILES} more | |")
    summary = (report.get("agent") or {}).get("summary")
    if summary:
        lines += ["", f"> {str(summary)[:500]}"]
    lines += [
        "",
        "Nothing here is applied by Octopoda: review it and merge it yourself. "
        "The warehouse change is a separate proposal.",
    ]
    return "\n".join(lines).rstrip() + "\n"


PROPOSAL_PR_MARKER = "<!-- octopoda:proposal -->"


def render_proposal_pr(
    *,
    architecture: str,
    proposal_id: str,
    title: str,
    rationale: str | None,
    files: Sequence[str],
    links: dict[str, str] | None = None,
) -> str:
    """The body of the pull request that carries an accepted proposal to the repository."""
    links = links or {}
    lines = [
        PROPOSAL_PR_MARKER,
        f"### Octopoda · `{architecture}` · proposal `{proposal_id}`",
        "",
        f"**{title}**",
        "",
    ]
    if rationale:
        lines += [f"> {rationale.strip()[:1200]}", ""]
    lines += [
        f"{len(files)} Terraform file(s) change in this repository:",
        "",
        *[f"- `{path}`" for path in sorted(files)[:MAX_FIX_FILES]],
    ]
    if len(files) > MAX_FIX_FILES:
        lines.append(f"- … {len(files) - MAX_FIX_FILES} more")
    lines += [
        "",
        "This is the Terraform Octopoda renders for the proposal, committed on a branch. Nothing is",
        "applied by Octopoda: review it, merge it yourself, and the merge syncs back as a version.",
    ]
    if links:
        lines += ["", " · ".join(f"[{label}]({url})" for label, url in links.items())]
    return "\n".join(lines).rstrip() + "\n"


# --- version range -------------------------------------------------------------------------------


def edge_diff(before: Sequence[Any], after: Sequence[Any]) -> dict[str, list[str]]:
    """Connections diff by ``(source, target, intent)``; items have those three attributes."""
    old = {_edge_label(edge) for edge in before}
    new = {_edge_label(edge) for edge in after}
    return {"added": sorted(new - old), "removed": sorted(old - new)}


def range_verdict(report: dict[str, Any]) -> str:
    """``fail``: a new critical finding. ``warn``: a new high finding or a side without a finished
    scan. ``pass`` otherwise."""
    findings = report.get("findings") or {}
    new = findings.get("newBySeverity") or {}
    if new.get("critical", 0):
        return "fail"
    if new.get("high", 0) or not findings.get("complete", False):
        return "warn"
    return "pass"


def render_range_comment(
    report: dict[str, Any], *, architecture: str, links: dict[str, str] | None = None
) -> str:
    base, head = report.get("from") or {}, report.get("to") or {}
    icon = {"pass": "✅", "warn": "⚠️", "fail": "❌"}.get(str(report.get("verdict")), "•")
    lines = [
        RANGE_MARKER,
        f"### {icon} Octopoda · `{architecture}` · {base.get('label', '?')} → {head.get('label', '?')}",
        "",
    ]
    diff = report.get("diff") or {}
    edges = report.get("connections") or {}
    if any(diff.get(key) for key in ("added", "changed", "removed")) or any(edges.values()):
        lines += ["| Changes | Count | |", "| --- | ---: | --- |"]
        for label, key in (("Added", "added"), ("Changed", "changed"), ("Removed", "removed")):
            lines.append(_row(f"Components {label.lower()}", diff.get(key) or []))
        for key in ("added", "removed"):
            if edges.get(key):
                lines.append(_row(f"Connections {key}", edges[key]))
    else:
        lines.append("No component or connection changes.")

    cost = report.get("cost") or {}
    if cost.get("deltaCents") is not None:
        delta = int(cost["deltaCents"])
        sign = "+" if delta > 0 else ""
        lines += [
            "",
            f"**Cost** {_money(cost['fromCents'])} → {_money(cost['toCents'])} / month "
            f"({sign}{_money(delta)})",
        ]
    elif cost.get("missing"):
        lines += ["", f"**Cost** not estimated for {', '.join(cost['missing'])}"]

    lines += ["", *_range_findings(report.get("findings") or {})]
    if links:
        lines += ["", " · ".join(f"[{label}]({url})" for label, url in links.items())]
    return "\n".join(lines).rstrip() + "\n"


def _range_findings(findings: dict[str, Any]) -> list[str]:
    new = findings.get("newBySeverity") or {}
    fixed = findings.get("fixedBySeverity") or {}
    counts = " · ".join(f"{new.get(level, 0)} {level}" for level in SEVERITIES if new.get(level))
    lines = [
        f"**Findings** {new.get('total', 0)} new{f' ({counts})' if counts else ''} · "
        f"{fixed.get('total', 0)} fixed · {findings.get('unchanged', 0)} unchanged"
        + (f" · {findings['waived']} waived" if findings.get("waived") else "")
    ]
    if findings.get("missing"):
        lines.append(
            f"> Not scanned yet: {', '.join(findings['missing'])} — "
            "the delta is incomplete until a scan finishes."
        )
    if findings.get("truncated"):
        lines.append("> Large result: only the worst findings were compared.")
    for title, key, limit in (("New", "topNew", MAX_NEW_ROWS), ("Fixed", "topFixed", MAX_FIXED_ROWS)):
        rows = findings.get(key) or []
        if not rows:
            continue
        lines += ["", f"| {title} | Rule | Where |", "| --- | --- | --- |"]
        for item in rows[:limit]:
            where = f"{item.get('file') or ''}:{item.get('line') or ''}".strip(":") or (
                item.get("component") or ""
            )
            title_text = str(item.get("title", ""))[:80]
            lines.append(f"| {item.get('severity')} | `{item.get('ruleId')}` {title_text} | {where} |")
    return lines


def _row(label: str, items: Sequence[str]) -> str:
    shown = ", ".join(f"`{item}`" for item in items[:MAX_HANDLES])
    if len(items) > MAX_HANDLES:
        shown += " …"
    return f"| {label} | {len(items)} | {shown} |"


def _edge_label(edge: Any) -> str:
    return f"{edge.source} → {edge.target} ({edge.intent})"


def _money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(int(cents)) / 100:,.2f}"


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


__all__ = [
    "FIX_PR_MARKER",
    "MARKER",
    "PROPOSAL_PR_MARKER",
    "RANGE_MARKER",
    "component_diff",
    "edge_diff",
    "range_verdict",
    "render_comment",
    "render_fix_pr",
    "render_proposal_pr",
    "render_range_comment",
    "verdict",
]

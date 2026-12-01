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
    links = links or {}
    icon = {"pass": "✅", "warn": "⚠️", "fail": "❌"}.get(str(report.get("verdict")), "•")
    repo = report.get("repository") or {}
    lines = [
        MARKER,
        f"### {icon} Octopoda · `{architecture}`",
        "",
        f"`{repo.get('fullName', '?')}` @ `{repo.get('branch', '?')}` · "
        f"commit `{str(repo.get('commitSha', ''))[:12]}`",
        "",
    ]
    if report.get("status") == "failed":
        error = report.get("error") or {}
        lines += [
            f"**Sync failed** at `{error.get('step', '?')}`: {error.get('message', 'unknown error')}",
            "",
        ]

    plan = report.get("plan") or {}
    if plan.get("summary"):
        counts = plan["summary"]
        lines.append(
            f"**Plan** +{counts.get('add', 0)} ~{counts.get('change', 0)} -{counts.get('destroy', 0)}"
        )
    elif plan.get("error"):
        lines.append(f"**Plan** unavailable — {plan['error'].get('message', 'plan failed')[:300]}")

    imported = report.get("import") or {}
    if imported:
        coverage = imported.get("coverage") or {}
        lines.append(
            f"**Import** {coverage.get('supported', 0)}/{coverage.get('total', 0)} mapped"
            + (
                f", {len(imported['unmapped'])} generic ({', '.join(imported['unmapped'])})"
                if imported.get("unmapped")
                else ""
            )
            + (f" · proposal `{imported['proposalId']}`" if imported.get("proposalId") else "")
        )

    diff = report.get("diff")
    if diff:
        lines += ["", "| Components | Count | |", "| --- | ---: | --- |"]
        for label, key in (("Added", "added"), ("Changed", "changed"), ("Removed", "removed")):
            handles = diff.get(key) or []
            shown = ", ".join(f"`{handle}`" for handle in handles[:MAX_HANDLES])
            if len(handles) > MAX_HANDLES:
                shown += " …"
            lines.append(f"| {label} | {len(handles)} | {shown} |")

    cost = report.get("cost")
    if cost:
        delta = int(cost.get("deltaCents", 0))
        sign = "+" if delta > 0 else ""
        lines += [
            "",
            f"**Cost** {_money(cost.get('currentCents', 0))} → {_money(cost.get('proposedCents', 0))} "
            f"/ month ({sign}{_money(delta)})",
        ]

    findings = report.get("findings") or {}
    summary = findings.get("summary") or {}
    if findings:
        counts = " · ".join(f"{summary.get(level, 0)} {level}" for level in SEVERITIES if summary.get(level))
        lines += ["", f"**Findings** {summary.get('total', 0)} ({counts or 'none'})"]
        top = findings.get("top") or []
        if top:
            lines += ["", "| Severity | Rule | Where |", "| --- | --- | --- |"]
            for item in top[:5]:
                where = f"{item.get('file') or ''}:{item.get('line') or ''}".strip(":")
                title = str(item.get("title", ""))[:80]
                lines.append(f"| {item.get('severity')} | `{item.get('ruleId')}` {title} | {where} |")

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
    "MARKER",
    "RANGE_MARKER",
    "component_diff",
    "edge_diff",
    "range_verdict",
    "render_comment",
    "render_range_comment",
    "verdict",
]

"""Fresh findings for the specialists: scan the architecture as it is *now*, in a sandbox.

Stored findings belong to the last scanned version, which can be older than the head (or missing:
"no open findings" when nothing was ever scanned). So a specialist that reasons about security or
reliability first renders the current head to Terraform and runs ``fmt``/``init``/``validate`` and
Checkov in an isolated sandbox (``sandbox_scan``; nothing stored, credentials never involved). The
stored findings are the fallback when the sandbox is unavailable. One scan per run: the security
agent and the advisor share it.

The reviewer scans a proposal *and* the head, and reports only what the proposal introduces.
"""

from __future__ import annotations

from typing import Any

from app.modules.agents.application.skills.base import SkillContext

SEVERITY_ORDER = ("critical", "high", "medium", "low", "info")
BLOCKING = frozenset({"critical", "high"})


async def current_findings(ctx: SkillContext, agent: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """``(findings, summary)`` for the current head; cached on the run's context."""
    if ctx._scan is not None:
        return ctx._scan
    revision = int((await ctx.graph()).get("revision", 0))
    await ctx.step("scan", agent, target="head", revision=revision)
    result = await ctx.call("sandbox_scan")
    checkov = next((step for step in result.get("steps", []) if step.get("id") == "checkov"), None)
    if "error" not in result and checkov is not None and not checkov.get("ok"):
        # The scanner itself failed: that is "no scan", never "no findings".
        result = {"error": {"message": f"Checkov did not run (exit {checkov.get('exitCode')})"}}
    if "error" not in result:
        findings = [dict(item) for item in result.get("findings", [])]
        summary: dict[str, Any] = {
            "source": "sandbox",
            "revision": revision,
            "ok": bool(result.get("ok")),
            "findings": len(findings),
            "bySeverity": by_severity(findings),
            "steps": [
                {
                    "id": step.get("id"),
                    "ok": step.get("ok"),
                    **({"skipped": True} if step.get("skipped") else {}),
                }
                for step in result.get("steps", [])
            ],
        }
    else:
        stored = await ctx.call("get_findings")
        findings = [item for item in stored.get("findings", []) if not item.get("orphaned")]
        summary = {
            "source": "stored",
            "revision": revision,
            "findings": len(findings),
            "bySeverity": by_severity(findings),
            "skipped": str(result["error"].get("message", "sandbox unavailable"))[:200],
        }
    ctx.report["scan"] = summary
    ctx._scan = (findings, summary)
    return ctx._scan


async def proposal_findings(
    ctx: SkillContext, proposal_id: str, agent: str
) -> tuple[list[dict[str, Any]], dict[str, Any]] | str:
    """``(findings, summary)`` of the graph a proposal would produce, or why it could not scan."""
    await ctx.step("scan", agent, target="proposal", proposalId=proposal_id)
    result = await ctx.call("sandbox_scan", proposalId=proposal_id)
    checkov = next((step for step in result.get("steps", []) if step.get("id") == "checkov"), None)
    if "error" not in result and checkov is not None and not checkov.get("ok"):
        result = {"error": {"message": "Checkov did not run on the proposal"}}
    if "error" in result:
        return str(result["error"].get("message", "sandbox unavailable"))[:200]
    findings = [dict(item) for item in result.get("findings", [])]
    return findings, {
        "source": "sandbox",
        "proposalId": proposal_id,
        "ok": bool(result.get("ok")),
        "findings": len(findings),
        "bySeverity": by_severity(findings),
    }


async def introduced_by(ctx: SkillContext, proposal_id: str, agent: str) -> dict[str, Any]:
    """Scan the proposal and the head; the findings only the proposal has are what it introduces."""
    head, head_summary = await current_findings(ctx, agent)
    scanned = await proposal_findings(ctx, proposal_id, agent)
    if isinstance(scanned, str):
        return {"skipped": scanned}
    known = {_key(item) for item in head}
    after = scanned[0]
    new = [item for item in after if _key(item) not in known]
    fixed = [item for item in head if _key(item) not in {_key(other) for other in after}]
    return {
        "source": "sandbox",
        "valid": bool(scanned[1].get("ok")) or not any(item.get("severity") in BLOCKING for item in new),
        "introduced": [_brief(item) for item in _ranked(new)][:10],
        "resolved": [_brief(item) for item in _ranked(fixed)][:10],
        "blocking": sum(1 for item in new if item.get("severity") in BLOCKING),
        "headSource": head_summary.get("source"),
    }


def by_severity(findings: list[dict[str, Any]]) -> dict[str, int]:
    return {level: sum(1 for item in findings if item.get("severity") == level) for level in SEVERITY_ORDER}


def describe(summary: dict[str, Any]) -> str:
    """One line: what was scanned and what it found."""
    counts = summary.get("bySeverity") or {}
    found = ", ".join(f"{counts[level]} {level}" for level in SEVERITY_ORDER if counts.get(level))
    if summary.get("source") == "sandbox":
        return (
            f"Scanned the current architecture (revision {summary.get('revision')}) in a sandbox with "
            f"Checkov: {found or 'no findings'}."
        )
    return (
        f"The sandbox was unavailable ({summary.get('skipped')}), so this uses the last stored scan: "
        f"{found or 'no findings'}."
    )


def _key(item: dict[str, Any]) -> tuple[str, str]:
    return (str(item.get("ruleId")), str(item.get("handle") or item.get("componentId") or item.get("file")))


def _ranked(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        items,
        key=lambda item: (
            SEVERITY_ORDER.index(item["severity"]) if item.get("severity") in SEVERITY_ORDER else 9,
            str(item.get("ruleId")),
        ),
    )


def _brief(item: dict[str, Any]) -> str:
    where = item.get("handle") or item.get("file") or "architecture"
    return f"{item.get('severity')}: {item.get('title')} on `{where}` ({item.get('ruleId')})"


__all__ = ["by_severity", "current_findings", "describe", "introduced_by"]

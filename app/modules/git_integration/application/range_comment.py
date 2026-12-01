"""PR comment for a version range (M-GIT-01): ``GET /v1/architectures/{a}/pr-comment?from=&to=``.

Read-only and computed on request: components and connections diffed between the two immutable
versions, the findings delta from evidence (by stable fingerprint) and the cost of each version's
latest estimate. It needs no repository binding. The GitHub App (phase 2) posts the same markdown.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from app.core.ids import IdPrefix, encode
from app.modules.git_integration.application import policy
from app.modules.git_integration.domain.report import (
    component_diff,
    edge_diff,
    range_verdict,
    render_range_comment,
)
from app.modules.git_integration.ports.outbound import (
    DeltaFinding,
    EstimateReader,
    FindingsDeltaReader,
    GraphNode,
    VersionInfo,
    VersionReader,
)
from app.shared.authz import ActorContext


@dataclass(frozen=True, slots=True)
class RangeComment:
    markdown: str
    report: dict[str, Any]


class RangeCommentService:
    def __init__(
        self, versions: VersionReader, findings: FindingsDeltaReader, estimates: EstimateReader
    ) -> None:
        self._versions = versions
        self._findings = findings
        self._estimates = estimates

    async def render(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        architecture_id: UUID,
        architecture: str,
        from_ref: str,
        to_ref: str,
    ) -> RangeComment:
        policy.require_read(actor)
        base = await self._resolve(org_id, architecture_id, from_ref)
        head = await self._resolve(org_id, architecture_id, to_ref)
        before = await self._versions.contents(org_id, architecture_id, base.id)
        after = await self._versions.contents(org_id, architecture_id, head.id)
        delta = await self._findings.delta(org_id, architecture_id, base.id, head.id)
        handles = {node.id: node.handle for node in [*before.nodes, *after.nodes]}
        report: dict[str, Any] = {
            "kind": "version-range",
            "from": _version(base),
            "to": _version(head),
            "diff": component_diff(before.nodes, after.nodes),
            "connections": edge_diff(before.edges, after.edges),
            "cost": await self._cost(org_id, architecture_id, base, head),
            "findings": {
                "complete": delta.base_scanned and delta.head_scanned,
                "missing": [
                    version.label
                    for version, scanned in ((base, delta.base_scanned), (head, delta.head_scanned))
                    if not scanned
                ],
                "newBySeverity": dict(delta.new_by_severity),
                "fixedBySeverity": dict(delta.fixed_by_severity),
                "unchanged": delta.unchanged,
                "waived": delta.waived,
                "truncated": delta.truncated,
                "topNew": [_finding(item, handles) for item in delta.new[:20]],
                "topFixed": [_finding(item, handles) for item in delta.fixed[:20]],
            },
        }
        report["verdict"] = range_verdict(report)
        public = encode(IdPrefix.ARCHITECTURE, architecture_id)
        links = {
            "Diff": f"/v1/architectures/{public}/diff?from={base.seq}&to={head.seq}",
            "Findings delta": f"/v1/architectures/{public}/findings/delta?from={base.seq}&to={head.seq}",
        }
        return RangeComment(
            markdown=render_range_comment(report, architecture=architecture, links=links), report=report
        )

    async def _resolve(self, org_id: UUID, architecture_id: UUID, ref: str) -> VersionInfo:
        found = await self._versions.resolve(org_id, architecture_id, ref)
        if found is None:
            raise policy.not_found(f"Version {ref!r}")
        return found

    async def _cost(
        self, org_id: UUID, architecture_id: UUID, base: VersionInfo, head: VersionInfo
    ) -> dict[str, Any]:
        before = await self._estimates.total_cents(org_id, architecture_id, base.id)
        after = await self._estimates.total_cents(org_id, architecture_id, head.id)
        if before is None or after is None:
            missing = [v.label for v, total in ((base, before), (head, after)) if total is None]
            return {"fromCents": before, "toCents": after, "deltaCents": None, "missing": missing}
        return {"fromCents": before, "toCents": after, "deltaCents": after - before, "missing": []}


def _version(version: VersionInfo) -> dict[str, Any]:
    return {"versionId": encode(IdPrefix.VERSION, version.id), "seq": version.seq, "label": version.label}


def _finding(item: DeltaFinding, handles: dict[str, str]) -> dict[str, Any]:
    return {
        "severity": item.severity,
        "ruleId": item.rule_id,
        "title": item.title,
        "file": item.file,
        "line": item.line,
        "component": handles.get(str(item.component_id)) if item.component_id else None,
    }


__all__ = ["GraphNode", "RangeComment", "RangeCommentService"]

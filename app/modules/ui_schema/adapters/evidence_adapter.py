"""`BadgeReader` over the evidence port: open findings and monthly cost of one component."""

from uuid import UUID

from app.modules.evidence.ports.inbound import EvidencePort
from app.modules.ui_schema.ports.outbound import ComponentBadges

_SEVERITIES = ("critical", "high", "medium", "low", "info")


class EvidenceBadgeReader:
    def __init__(self, evidence: EvidencePort) -> None:
        self._evidence = evidence

    async def badges(self, org_id: UUID, architecture_id: UUID, component_id: UUID) -> ComponentBadges:
        findings = await self._evidence.get_findings(org_id, architecture_id)
        counts = dict.fromkeys(_SEVERITIES, 0)
        version_id = None
        for finding in findings:
            version_id = version_id or finding.version_id
            if finding.component_id == component_id and getattr(finding, "status", "open") == "open":
                counts[finding.severity.value] = counts.get(finding.severity.value, 0) + 1
        counts["total"] = sum(counts[level] for level in _SEVERITIES)
        estimate = await self._evidence.get_estimate(org_id, architecture_id)
        cost = None
        if estimate is not None:
            cost = sum(line.monthly_cents for line in estimate.lines if line.component_id == component_id)
        return ComponentBadges(findings=counts, monthly_cost_cents=cost, version_id=version_id)


__all__ = ["EvidenceBadgeReader"]

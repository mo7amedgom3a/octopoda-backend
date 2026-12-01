"""``EvidenceBackend`` over evidence's inbound ports (findings, estimate, proposal cost)."""

from uuid import UUID

from app.modules.agents.ports.outbound import JsonDict
from app.modules.evidence.ports.inbound import CostDeltaPort, EvidencePort


class EvidenceToolBackend:
    def __init__(self, evidence: EvidencePort, costs: CostDeltaPort) -> None:
        self._evidence = evidence
        self._costs = costs

    async def findings(self, org_id: UUID, architecture_id: UUID) -> list[JsonDict]:
        found = await self._evidence.get_findings(org_id, architecture_id)
        return [
            {
                "ruleId": item.rule_id,
                "tool": item.tool,
                "severity": item.severity.value,
                "title": item.title,
                "message": item.message[:500],
                "componentId": str(item.component_id) if item.component_id else None,
                "connectionId": str(item.connection_id) if item.connection_id else None,
                "file": item.file,
                "line": item.line,
                "orphaned": item.orphaned_at is not None,
            }
            for item in found
        ]

    async def estimate(self, org_id: UUID, architecture_id: UUID) -> JsonDict | None:
        estimate = await self._evidence.get_estimate(org_id, architecture_id)
        if estimate is None:
            return None
        return {
            "totalCents": estimate.total_cents,
            "currency": estimate.currency,
            "hiddenCents": estimate.hidden_cents,
            "lines": [
                {
                    "componentId": str(line.component_id) if line.component_id else None,
                    "label": line.label,
                    "monthlyCents": line.monthly_cents,
                    "category": line.category,
                    "hidden": line.is_hidden,
                }
                for line in sorted(estimate.lines, key=lambda item: -item.monthly_cents)
            ],
        }

    async def proposal_cost(self, org_id: UUID, proposal_id: UUID) -> JsonDict | None:
        delta = await self._costs.cost_delta(org_id, proposal_id)
        if delta is None:
            return None
        return {
            "currentCents": delta.current_cents,
            "proposedCents": delta.proposed_cents,
            "deltaCents": delta.delta_cents,
            "currency": delta.currency,
        }


__all__ = ["EvidenceToolBackend"]

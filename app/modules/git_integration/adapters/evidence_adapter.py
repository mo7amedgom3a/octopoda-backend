"""Repository scans and proposal cost through the evidence module's inbound ports."""

from uuid import UUID

from app.modules.evidence.ports.inbound import (
    CostDeltaPort,
    EvidencePort,
    FindingDTO,
    FindingsDeltaPort,
    SourceScanPort,
    SourceScanRequest,
)
from app.modules.git_integration.ports.outbound import CostDelta, DeltaFinding, FindingsDelta, ScanResult
from app.shared.vocabulary import ActorRef


class EvidenceRepoScanner:
    def __init__(self, scanner: SourceScanPort) -> None:
        self._scanner = scanner

    async def scan(
        self,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        actor: ActorRef,
        files: dict[str, str],
        source_addresses: dict[str, str],
        trigger: str = "repo-sync",
    ) -> ScanResult:
        outcome = await self._scanner.scan(
            SourceScanRequest(
                org_id=org_id,
                project_id=project_id,
                architecture_id=architecture_id,
                requested_by=actor,
                files=files,
                include_plan=True,
                source_addresses=source_addresses,
                trigger=trigger,
            )
        )
        return ScanResult(
            run_id=outcome.run_id,
            status=outcome.status,
            summary=dict(outcome.summary),
            plan=outcome.plan,
            plan_error=outcome.plan_error,
            plan_summary=outcome.plan_summary,
            top_findings=outcome.top_findings,
            error=outcome.error,
        )


class EvidenceCostReader:
    def __init__(self, costs: CostDeltaPort) -> None:
        self._costs = costs

    async def cost_delta(self, org_id: UUID, proposal_id: UUID) -> CostDelta | None:
        delta = await self._costs.cost_delta(org_id, proposal_id)
        if delta is None:
            return None
        return CostDelta(
            current_cents=delta.current_cents,
            proposed_cents=delta.proposed_cents,
            delta_cents=delta.delta_cents,
            currency=delta.currency,
        )


class EvidenceFindingsDeltaReader:
    def __init__(self, deltas: FindingsDeltaPort) -> None:
        self._deltas = deltas

    async def delta(
        self, org_id: UUID, architecture_id: UUID, base_version_id: UUID, head_version_id: UUID
    ) -> FindingsDelta:
        found = await self._deltas.findings_delta(org_id, architecture_id, base_version_id, head_version_id)
        return FindingsDelta(
            base_scanned=found.base.scanned,
            head_scanned=found.head.scanned,
            new=tuple(_finding(item) for item in found.new),
            fixed=tuple(_finding(item) for item in found.fixed),
            new_by_severity=dict(found.new_by_severity),
            fixed_by_severity=dict(found.fixed_by_severity),
            unchanged=found.unchanged,
            waived=found.waived,
            truncated=found.truncated,
        )


class EvidenceEstimateReader:
    def __init__(self, evidence: EvidencePort) -> None:
        self._evidence = evidence

    async def total_cents(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> int | None:
        estimate = await self._evidence.get_estimate(org_id, architecture_id, version_id=version_id)
        return estimate.total_cents if estimate is not None else None


def _finding(item: FindingDTO) -> DeltaFinding:
    return DeltaFinding(
        severity=item.severity.value,
        rule_id=item.rule_id,
        title=item.title,
        file=item.file,
        line=item.line,
        component_id=item.component_id,
    )


__all__ = [
    "EvidenceCostReader",
    "EvidenceEstimateReader",
    "EvidenceFindingsDeltaReader",
    "EvidenceRepoScanner",
]

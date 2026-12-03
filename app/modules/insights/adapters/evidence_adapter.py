"""``EvidenceReader`` over the evidence module's ``EvidenceStats``."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from app.modules.evidence.ports.inbound import EvidenceStats
from app.modules.insights.ports.outbound import EstimateEntry, RuleEntry, ScanEntry, WaiverEntry


class EvidenceStatsAdapter:
    def __init__(self, stats: EvidenceStats) -> None:
        self._stats = stats

    async def latest_estimates(
        self, org_id: UUID, architecture_ids: Sequence[UUID]
    ) -> dict[UUID, EstimateEntry]:
        found = await self._stats.latest_estimates(org_id, architecture_ids)
        return {
            architecture_id: EstimateEntry(
                architecture_id=dto.architecture_id,
                version_id=dto.version_id,
                total_cents=dto.total_cents,
                currency=dto.currency,
                price_date=dto.price_date,
                created_at=dto.created_at,
                by_category=dict(dto.by_category),
            )
            for architecture_id, dto in found.items()
        }

    async def latest_scans(self, org_id: UUID, architecture_ids: Sequence[UUID]) -> dict[UUID, ScanEntry]:
        found = await self._stats.latest_scans(org_id, architecture_ids)
        return {
            architecture_id: ScanEntry(
                architecture_id=dto.architecture_id,
                run_id=dto.run_id,
                version_id=dto.version_id,
                status=dto.status,
                finished_at=dto.finished_at,
                open_by_severity=dict(dto.open_by_severity),
                waived=dto.waived,
            )
            for architecture_id, dto in found.items()
        }

    async def running_scans(self, org_id: UUID, architecture_ids: Sequence[UUID]) -> dict[UUID, UUID]:
        return await self._stats.running_scans(org_id, architecture_ids)

    async def top_rules(self, org_id: UUID, version_ids: Sequence[UUID], *, limit: int) -> list[RuleEntry]:
        return [
            RuleEntry(
                rule_id=dto.rule_id,
                tool=dto.tool,
                severity=str(dto.severity),
                title=dto.title,
                count=dto.count,
                architectures=dto.architectures,
            )
            for dto in await self._stats.top_rules(org_id, version_ids, limit=limit)
        ]

    async def expiring_waivers(
        self, org_id: UUID, *, until: datetime, architecture_ids: Sequence[UUID]
    ) -> list[WaiverEntry]:
        found = await self._stats.expiring_waivers(org_id, until=until, architecture_ids=architecture_ids)
        return [
            WaiverEntry(
                reason=dto.reason,
                expires_at=dto.expires_at,
                finding_id=dto.finding_id,
                architecture_id=dto.architecture_id,
                rule_id=dto.rule_id,
                title=dto.title,
                severity=str(dto.severity) if dto.severity else None,
            )
            for dto in found
        ]

    async def version_totals(
        self, org_id: UUID, architecture_id: UUID, version_ids: Sequence[UUID]
    ) -> dict[UUID, int]:
        return await self._stats.version_totals(org_id, architecture_id, version_ids)


__all__ = ["EvidenceStatsAdapter"]

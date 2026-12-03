"""``VersionReader`` over the versions module's ``VersionStats``."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from app.modules.insights.ports.outbound import VersionEntry
from app.modules.versions.ports.inbound import VersionStats, VersionSummaryDTO


class VersionStatsAdapter:
    def __init__(self, stats: VersionStats) -> None:
        self._stats = stats

    async def latest(self, org_id: UUID, architecture_ids: Sequence[UUID]) -> dict[UUID, VersionEntry]:
        found = await self._stats.latest(org_id, architecture_ids)
        return {architecture_id: _entry(dto) for architecture_id, dto in found.items()}

    async def count_since(self, org_id: UUID, architecture_ids: Sequence[UUID], since: datetime) -> int:
        return await self._stats.count_since(org_id, architecture_ids, since)

    async def recent(self, org_id: UUID, architecture_id: UUID, *, limit: int) -> list[VersionEntry]:
        return [_entry(dto) for dto in await self._stats.recent(org_id, architecture_id, limit=limit)]


def _entry(dto: VersionSummaryDTO) -> VersionEntry:
    return VersionEntry(
        id=dto.id,
        architecture_id=dto.architecture_id,
        seq=dto.seq,
        label=dto.label,
        message=dto.message,
        created_at=dto.created_at,
        created_by=dto.created_by,
    )


__all__ = ["VersionStatsAdapter"]

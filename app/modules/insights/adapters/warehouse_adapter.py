"""``ProposalReader`` over the warehouse module's ``ProposalStats``."""

from collections.abc import Sequence
from uuid import UUID

from app.modules.warehouse.ports.inbound import ProposalStats


class ProposalStatsAdapter:
    def __init__(self, stats: ProposalStats) -> None:
        self._stats = stats

    async def open_counts(self, org_id: UUID, architecture_ids: Sequence[UUID]) -> dict[UUID, int]:
        return await self._stats.open_counts(org_id, architecture_ids)


__all__ = ["ProposalStatsAdapter"]

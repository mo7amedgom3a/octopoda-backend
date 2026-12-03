"""``ProposalStats``: open-proposal counts per architecture in one grouped query."""

from collections.abc import Sequence
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.warehouse.domain.value_objects import ProposalStatus
from app.modules.warehouse.infrastructure.models import ProposalRow


class SqlProposalStats:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def open_counts(self, org_id: UUID, architecture_ids: Sequence[UUID]) -> dict[UUID, int]:
        if not architecture_ids:
            return {}
        rows = (
            await self._session.execute(
                sa.select(ProposalRow.architecture_id, sa.func.count())
                .where(
                    ProposalRow.org_id == org_id,
                    ProposalRow.architecture_id.in_(list(architecture_ids)),
                    ProposalRow.status == ProposalStatus.OPEN,
                )
                .group_by(ProposalRow.architecture_id)
            )
        ).all()
        return {architecture_id: int(count) for architecture_id, count in rows}


__all__ = ["SqlProposalStats"]

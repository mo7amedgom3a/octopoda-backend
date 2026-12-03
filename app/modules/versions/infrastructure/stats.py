"""``VersionStats``: newest version per architecture and recent-version reads, batched."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.versions.domain.value_objects import VersionStatus
from app.modules.versions.infrastructure.models import VersionRow
from app.modules.versions.ports.inbound import VersionSummaryDTO
from app.shared.vocabulary import ActorRef


class SqlVersionStats:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def latest(self, org_id: UUID, architecture_ids: Sequence[UUID]) -> dict[UUID, VersionSummaryDTO]:
        if not architecture_ids:
            return {}
        stmt = (
            sa.select(VersionRow)
            .where(
                VersionRow.org_id == org_id,
                VersionRow.architecture_id.in_(list(architecture_ids)),
                VersionRow.status == VersionStatus.READY,
            )
            .ext(distinct_on(VersionRow.architecture_id))
            .order_by(VersionRow.architecture_id, VersionRow.seq.desc())
        )
        rows = (await self._session.scalars(stmt)).all()
        return {row.architecture_id: _dto(row) for row in rows}

    async def count_since(self, org_id: UUID, architecture_ids: Sequence[UUID], since: datetime) -> int:
        if not architecture_ids:
            return 0
        stmt = sa.select(sa.func.count()).where(
            VersionRow.org_id == org_id,
            VersionRow.architecture_id.in_(list(architecture_ids)),
            VersionRow.status == VersionStatus.READY,
            VersionRow.created_at >= since,
        )
        return int(await self._session.scalar(stmt) or 0)

    async def recent(self, org_id: UUID, architecture_id: UUID, *, limit: int) -> list[VersionSummaryDTO]:
        stmt = (
            sa.select(VersionRow)
            .where(
                VersionRow.org_id == org_id,
                VersionRow.architecture_id == architecture_id,
                VersionRow.status == VersionStatus.READY,
            )
            .order_by(VersionRow.seq.desc())
            .limit(limit)
        )
        return [_dto(row) for row in (await self._session.scalars(stmt)).all()]


def _dto(row: VersionRow) -> VersionSummaryDTO:
    return VersionSummaryDTO(
        id=row.id,
        architecture_id=row.architecture_id,
        seq=row.seq,
        label=row.label,
        message=row.message,
        created_at=row.created_at,
        created_by=ActorRef.model_validate(row.created_by),
    )


__all__ = ["SqlVersionStats"]

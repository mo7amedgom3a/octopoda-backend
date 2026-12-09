"""SQL implementations of the versions repository ports. Append-only: nothing is ever updated."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.versions.domain.entities import Version, VersionEvidence
from app.modules.versions.infrastructure.models import VersionEvidenceRow, VersionRow
from app.shared.pagination import CursorKey


class SqlVersionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, version_id: UUID) -> Version | None:
        row = await self._session.scalar(sa.select(VersionRow).where(VersionRow.id == version_id).limit(1))
        return to_entity(Version, row) if row is not None else None

    async def get_by_seq(self, org_id: UUID, architecture_id: UUID, seq: int) -> Version | None:
        row = await self._session.scalar(
            sa.select(VersionRow)
            .where(
                VersionRow.org_id == org_id,
                VersionRow.architecture_id == architecture_id,
                VersionRow.seq == seq,
            )
            .limit(1)
        )
        return to_entity(Version, row) if row is not None else None

    async def latest(self, org_id: UUID, architecture_id: UUID) -> Version | None:
        row = await self._session.scalar(
            sa.select(VersionRow)
            .where(VersionRow.org_id == org_id, VersionRow.architecture_id == architecture_id)
            .order_by(VersionRow.seq.desc())
            .limit(1)
        )
        return to_entity(Version, row) if row is not None else None

    async def set_source_commit(self, version_id: UUID, sha: str) -> bool:
        result = await self._session.execute(
            sa.update(VersionRow)
            .where(VersionRow.id == version_id, VersionRow.source_commit.is_(None))
            .values(source_commit=sha)
        )
        return bool(getattr(result, "rowcount", 0))

    async def latest_per_architecture(self, *, created_after: datetime, limit: int) -> list[Version]:
        ranked = (
            sa.select(
                VersionRow.id,
                sa.func.row_number()
                .over(partition_by=VersionRow.architecture_id, order_by=VersionRow.seq.desc())
                .label("rank"),
            )
            .where(VersionRow.created_at > created_after)
            .subquery()
        )
        rows = await self._session.scalars(
            sa.select(VersionRow)
            .join(ranked, ranked.c.id == VersionRow.id)
            .where(ranked.c.rank == 1)
            .order_by(VersionRow.created_at, VersionRow.id)
            .limit(limit)
        )
        return [to_entity(Version, row) for row in rows.all()]

    async def find(
        self, org_id: UUID, architecture_id: UUID, *, after: CursorKey | None, limit: int
    ) -> list[Version]:
        stmt = sa.select(VersionRow).where(
            VersionRow.org_id == org_id,
            VersionRow.architecture_id == architecture_id,
        )
        if after is not None:
            stmt = stmt.where(sa.tuple_(VersionRow.created_at, VersionRow.id) < sa.tuple_(after[0], after[1]))
        stmt = stmt.order_by(VersionRow.created_at.desc(), VersionRow.id.desc()).limit(limit)
        rows = (await self._session.scalars(stmt)).all()
        return [to_entity(Version, row) for row in rows]

    async def insert(self, version: Version) -> Version:
        self._session.add(to_row(version, VersionRow))
        await self._session.flush()
        return version


class SqlVersionEvidenceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def link(self, links: Sequence[VersionEvidence]) -> None:
        if not links:
            return
        table = cast("sa.Table", VersionEvidenceRow.__table__)
        await self._session.execute(
            insert(table)
            .values([to_values(link, VersionEvidenceRow) for link in links])
            .on_conflict_do_nothing(index_elements=["version_id", "evidence_id"])
        )

    async def list_for_version(self, version_id: UUID) -> list[VersionEvidence]:
        rows: Any = (
            await self._session.scalars(
                sa.select(VersionEvidenceRow).where(VersionEvidenceRow.version_id == version_id)
            )
        ).all()
        return [to_entity(VersionEvidence, row) for row in rows]

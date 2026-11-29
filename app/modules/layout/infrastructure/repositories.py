"""SQL implementation of the layout repository.

``PUT`` is last-write-wins on one row keyed by ``(architecture_id, view_id, user_id)``; the unique
index is ``NULLS NOT DISTINCT``, so the shared layout (``user_id IS NULL``) is one row too. The
layout revision is bumped by the caller — it never touches ``warehouse.graph_heads.revision``.
"""

from typing import Any, cast
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity, to_values
from app.modules.layout.domain.entities import LayoutDocument
from app.modules.layout.infrastructure.models import LayoutRow


class SqlLayoutRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(
        self, org_id: UUID, architecture_id: UUID, view_id: str, user_id: UUID | None
    ) -> LayoutDocument | None:
        stmt = sa.select(LayoutRow).where(
            LayoutRow.org_id == org_id,
            LayoutRow.architecture_id == architecture_id,
            LayoutRow.view_id == view_id,
        )
        stmt = stmt.where(LayoutRow.user_id.is_(None) if user_id is None else LayoutRow.user_id == user_id)
        row = await self._session.scalar(stmt.limit(1))
        return to_entity(LayoutDocument, row) if row is not None else None

    async def upsert(self, document: LayoutDocument) -> LayoutDocument:
        table = cast("sa.Table", LayoutRow.__table__)
        values: dict[str, Any] = to_values(document, LayoutRow)
        stmt = insert(table).values(**values)
        updatable = {
            column.name: stmt.excluded[column.name]
            for column in table.columns
            if column.name not in {"id", "created_at", "architecture_id", "view_id", "user_id"}
        }
        await self._session.execute(
            stmt.on_conflict_do_update(
                index_elements=["architecture_id", "view_id", "user_id"], set_=updatable
            )
        )
        return document

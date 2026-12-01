"""SQL implementation of the audit repository: insert and keyset reads only.

Ordering is ``(occurred_at DESC, id DESC)`` (``ix_events_org_id_occurred_at``). There is no update
or delete method by design — corrections are new events.
"""

from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity, to_row
from app.modules.audit.domain.entities import AuditEvent
from app.modules.audit.domain.repositories import AuditFilter
from app.modules.audit.infrastructure.models import AuditEventRow
from app.shared.pagination import CursorKey


class SqlAuditRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def append(self, event: AuditEvent) -> None:
        self._session.add(to_row(event, AuditEventRow))
        await self._session.flush()

    async def exists_key(self, org_id: UUID, action: str, idempotency_key: str) -> bool:
        found = await self._session.scalar(
            sa.select(AuditEventRow.id)
            .where(
                AuditEventRow.org_id == org_id,
                AuditEventRow.action == action,
                AuditEventRow.detail["idempotencyKey"].astext == idempotency_key,
            )
            .limit(1)
        )
        return found is not None

    async def find(
        self, org_id: UUID, flt: AuditFilter, *, after: CursorKey | None, limit: int
    ) -> list[AuditEvent]:
        row = AuditEventRow
        stmt = sa.select(row).where(row.org_id == org_id)
        if flt.project_id is not None:
            stmt = stmt.where(row.project_id == flt.project_id)
        if flt.architecture_id is not None:
            stmt = stmt.where(row.architecture_id == flt.architecture_id)
        if flt.actor_id is not None:
            stmt = stmt.where(row.actor_id == flt.actor_id)
        if flt.action is not None:
            stmt = stmt.where(row.action == flt.action)
        if flt.subject_type is not None:
            stmt = stmt.where(row.subject_type == flt.subject_type)
        if flt.subject_id is not None:
            stmt = stmt.where(row.subject_id == flt.subject_id)
        if flt.since is not None:
            stmt = stmt.where(row.occurred_at >= flt.since)
        if flt.until is not None:
            stmt = stmt.where(row.occurred_at < flt.until)
        if after is not None:
            stmt = stmt.where(sa.tuple_(row.occurred_at, row.id) < sa.tuple_(after[0], after[1]))
        stmt = stmt.order_by(row.occurred_at.desc(), row.id.desc()).limit(limit)
        return [to_entity(AuditEvent, item) for item in (await self._session.scalars(stmt)).all()]


__all__ = ["SqlAuditRepository"]

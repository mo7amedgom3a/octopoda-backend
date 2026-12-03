"""``RecentActivity``: the newest audit events of an org (dashboards)."""

from collections.abc import Sequence
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity
from app.modules.audit.domain.entities import AuditEvent
from app.modules.audit.infrastructure.models import AuditEventRow
from app.modules.audit.ports.inbound import AuditEventDTO


class SqlRecentActivity:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def recent(
        self, org_id: UUID, *, limit: int, project_ids: Sequence[UUID] | None = None
    ) -> list[AuditEventDTO]:
        stmt = sa.select(AuditEventRow).where(AuditEventRow.org_id == org_id)
        if project_ids is not None:
            stmt = stmt.where(AuditEventRow.project_id.in_(list(project_ids)))
        stmt = stmt.order_by(AuditEventRow.occurred_at.desc(), AuditEventRow.id.desc()).limit(limit)
        events = [to_entity(AuditEvent, row) for row in (await self._session.scalars(stmt)).all()]
        return [
            AuditEventDTO(
                id=event.id,
                occurred_at=event.occurred_at,
                action=event.action,
                outcome=(event.detail or {}).get("outcome"),
                actor=event.actor,
                subject_type=event.subject_type,
                subject_id=event.subject_id,
                project_id=event.project_id,
                architecture_id=event.architecture_id,
            )
            for event in events
        ]


__all__ = ["SqlRecentActivity"]

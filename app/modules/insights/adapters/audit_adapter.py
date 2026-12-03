"""``ActivityReader`` over the audit module's ``RecentActivity``."""

from collections.abc import Sequence
from uuid import UUID

from app.modules.audit.ports.inbound import RecentActivity
from app.modules.insights.ports.outbound import ActivityEntry


class RecentActivityAdapter:
    def __init__(self, activity: RecentActivity) -> None:
        self._activity = activity

    async def recent(
        self, org_id: UUID, *, limit: int, project_ids: Sequence[UUID] | None
    ) -> list[ActivityEntry]:
        return [
            ActivityEntry(
                id=dto.id,
                occurred_at=dto.occurred_at,
                action=dto.action,
                outcome=dto.outcome,
                actor=dto.actor,
                subject_type=dto.subject_type,
                subject_id=dto.subject_id,
                project_id=dto.project_id,
                architecture_id=dto.architecture_id,
            )
            for dto in await self._activity.recent(org_id, limit=limit, project_ids=project_ids)
        ]


__all__ = ["RecentActivityAdapter"]

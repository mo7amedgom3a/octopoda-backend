"""``SyncReader`` over the sync module's ``SyncPort`` (health is per project)."""

from collections.abc import Sequence
from uuid import UUID

from app.modules.sync.ports.inbound import SyncPort


class SyncHealthAdapter:
    def __init__(self, sync: SyncPort) -> None:
        self._sync = sync

    async def project_status(self, org_id: UUID, project_ids: Sequence[UUID]) -> dict[UUID, str]:
        # One read per project: an org has few projects, and each read is two small queries.
        result: dict[UUID, str] = {}
        for project_id in dict.fromkeys(project_ids):
            health = await self._sync.project_health(org_id, project_id)
            result[project_id] = health.status
        return result


__all__ = ["SyncHealthAdapter"]

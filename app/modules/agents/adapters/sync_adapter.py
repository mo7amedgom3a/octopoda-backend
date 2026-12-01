"""``SyncBackend`` over the sync module's inbound port (project health, read-only)."""

from uuid import UUID

from app.modules.agents.ports.outbound import JsonDict
from app.modules.sync.ports.inbound import SyncPort


class SyncHealthBackend:
    def __init__(self, sync: SyncPort) -> None:
        self._sync = sync

    async def project_health(self, org_id: UUID, project_id: UUID) -> JsonDict:
        health = await self._sync.project_health(org_id, project_id)
        return {
            "status": health.status,
            "checkedAt": health.checked_at.isoformat(),
            "adapters": [
                {
                    "component": adapter.component,
                    "displayName": adapter.display_name,
                    "status": adapter.status,
                    "reasons": list(adapter.reasons),
                    "running": adapter.running,
                    "lagSeconds": adapter.lag_seconds,
                    "lastSuccessAt": adapter.last_success_at.isoformat() if adapter.last_success_at else None,
                }
                for adapter in health.adapters
            ],
        }


__all__ = ["SyncHealthBackend"]

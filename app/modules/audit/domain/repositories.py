"""Repository port for audit events (append + query; there is no update or delete)."""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.modules.audit.domain.entities import AuditEvent
from app.shared.pagination import CursorKey


@dataclass(frozen=True, slots=True)
class AuditFilter:
    project_id: UUID | None = None
    architecture_id: UUID | None = None
    actor_id: str | None = None
    action: str | None = None
    subject_type: str | None = None
    subject_id: str | None = None
    since: datetime | None = None
    until: datetime | None = None


class AuditRepository(Protocol):
    async def append(self, event: AuditEvent) -> None: ...

    async def exists_key(self, org_id: UUID, action: str, idempotency_key: str) -> bool: ...

    async def find(
        self, org_id: UUID, flt: AuditFilter, *, after: CursorKey | None, limit: int
    ) -> list[AuditEvent]: ...


__all__ = ["AuditFilter", "AuditRepository"]

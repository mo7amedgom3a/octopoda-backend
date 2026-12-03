"""Public contract of the audit module.

``AuditPort`` is the shared-kernel ``AuditTrail`` (``app.shared.audit``): agents and MCP append
``AuditEntry`` records (e.g. ``AuditAction.MCP_TOOL_CALL``) through ``get_audit_port`` /
``build_audit_port`` in ``app/api/deps.py``. Appends share the caller's transaction.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.shared.audit import AuditAction, AuditEntry, AuditOutcome, AuditTrail
from app.shared.vocabulary import ActorRef

AuditPort = AuditTrail


@dataclass(frozen=True, slots=True)
class AuditEventDTO:
    id: UUID
    occurred_at: datetime
    action: str
    outcome: str | None
    actor: ActorRef
    subject_type: str
    subject_id: str
    project_id: UUID | None
    architecture_id: UUID | None


class RecentActivity(Protocol):
    """Newest audit events of an org, for a caller that already checked the reader's role."""

    async def recent(
        self, org_id: UUID, *, limit: int, project_ids: Sequence[UUID] | None = None
    ) -> list[AuditEventDTO]: ...


__all__ = ["AuditAction", "AuditEntry", "AuditEventDTO", "AuditOutcome", "AuditPort", "RecentActivity"]

"""Audit entity: an append-only record of auth, change sets, approvals, exports, adapter events,
tool calls and admin actions (WH-8, 08 §12)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import Field

from app.shared.clock import utcnow
from app.shared.entity import Entity
from app.shared.vocabulary import ActorRef, ActorType


class AuditEvent(Entity):
    org_id: UUID
    actor_type: ActorType
    actor_id: str
    actor: ActorRef
    action: str  # 'change_set.apply', 'proposal.accept', 'token.create', 'mcp.tool_call'
    subject_type: str
    subject_id: str
    project_id: UUID | None = None
    architecture_id: UUID | None = None
    detail: dict[str, Any] | None = None
    request_id: str | None = None
    ip: str | None = None
    user_agent: str | None = None
    occurred_at: datetime = Field(default_factory=utcnow)

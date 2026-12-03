"""Execution entities: a sandbox workspace and the terminal tickets issued for it.

The desired state lives here (Postgres); the actual state lives on the execution node (containerd).
The lifecycle workflow is the only writer of status after creation.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import Field

from app.modules.execution.domain.exceptions import InvalidTransitionError
from app.modules.execution.domain.value_objects import (
    ACTIVE_STATUSES,
    ImageKey,
    Profile,
    WorkspaceStatus,
    can_transition,
)
from app.shared.clock import utcnow
from app.shared.entity import Entity
from app.shared.vocabulary import ActorRef


class Workspace(Entity):
    org_id: UUID
    project_id: UUID
    #: The architecture this sandbox was opened for (its Terminal page), if any.
    architecture_id: UUID | None = None
    created_by: ActorRef
    profile: Profile
    image_key: ImageKey
    status: WorkspaceStatus = WorkspaceStatus.PENDING
    # Observed on the node (filled by the lifecycle workflow).
    node_id: str | None = None
    container_id: str | None = None
    runtime: str | None = None
    workflow_id: str | None = None
    error: dict[str, Any] | None = None
    idempotency_key: str
    expires_at: datetime
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    ready_at: datetime | None = None
    deleted_at: datetime | None = None

    @property
    def active(self) -> bool:
        return self.status in ACTIVE_STATUSES

    def transition_to(self, target: WorkspaceStatus, *, at: datetime) -> bool:
        """Apply a status change. Re-applying the current status is a no-op (returns ``False``)."""
        if target == self.status:
            return False
        if not can_transition(self.status, target):
            raise InvalidTransitionError(self.status, target)
        self.status = target
        self.updated_at = at
        if target == WorkspaceStatus.READY:
            self.ready_at = at
            self.error = None
        elif target == WorkspaceStatus.DELETED:
            self.deleted_at = at
        return True


class TerminalTicket(Entity):
    """Audit record of an issued terminal ticket (the ticket itself is never stored)."""

    org_id: UUID
    workspace_id: UUID
    issued_to: ActorRef
    jti: str
    node_id: str | None = None
    issued_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime

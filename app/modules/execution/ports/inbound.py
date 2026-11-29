"""Public facade of the execution module (no other module consumes it yet)."""

from typing import Protocol
from uuid import UUID

from app.modules.execution.domain.entities import Workspace
from app.shared.authz import ActorContext


class ExecutionPort(Protocol):
    async def load(self, actor: ActorContext, workspace_id: UUID) -> Workspace: ...

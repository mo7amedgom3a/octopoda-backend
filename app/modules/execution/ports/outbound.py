"""Capabilities the execution module needs from infrastructure."""

from typing import Any, Protocol

from app.modules.execution.domain.entities import Workspace
from app.modules.execution.domain.value_objects import WorkspaceSignal


class WorkspaceOrchestrator(Protocol):
    """Durable lifecycle orchestration (Temporal in production)."""

    async def start_lifecycle(
        self, workspace: Workspace, *, workspace_public_id: str, ttl_seconds: int
    ) -> str:
        """Start the lifecycle workflow (idempotent per workspace) and return its id."""
        ...

    async def signal(self, workflow_id: str, signal: WorkspaceSignal) -> None: ...


class TicketSigner(Protocol):
    """Signs short-lived terminal tickets verified by the execution gateway."""

    @property
    def available(self) -> bool: ...

    def sign(self, claims: dict[str, Any]) -> str: ...

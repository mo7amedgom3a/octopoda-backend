"""Repository protocols for the execution module."""

from typing import Protocol
from uuid import UUID

from app.modules.execution.domain.entities import TerminalTicket, Workspace


class WorkspaceRepository(Protocol):
    async def insert(self, workspace: Workspace) -> Workspace | None:
        """Insert, or ``None`` when the org's idempotency key already exists."""
        ...

    async def get(self, workspace_id: UUID) -> Workspace | None: ...

    async def get_for_update(self, workspace_id: UUID) -> Workspace | None: ...

    async def get_by_key(self, org_id: UUID, idempotency_key: str) -> Workspace | None: ...

    async def update(self, workspace: Workspace) -> Workspace: ...

    async def list_for_project(
        self, org_id: UUID, project_id: UUID, *, include_deleted: bool, limit: int
    ) -> list[Workspace]: ...

    async def count_active(self, org_id: UUID) -> int: ...


class TerminalTicketRepository(Protocol):
    async def insert(self, ticket: TerminalTicket) -> TerminalTicket: ...

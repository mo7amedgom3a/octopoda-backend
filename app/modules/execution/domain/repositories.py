"""Repository protocols for the execution module."""

from collections.abc import Collection
from typing import Protocol
from uuid import UUID

from app.modules.execution.domain.entities import TerminalTicket, Workspace
from app.modules.execution.domain.value_objects import ImageKey, WorkspaceStatus


class WorkspaceRepository(Protocol):
    async def insert(self, workspace: Workspace) -> Workspace | None:
        """Insert, or ``None`` when the org's idempotency key already exists."""
        ...

    async def get(self, workspace_id: UUID) -> Workspace | None: ...

    async def get_for_update(self, workspace_id: UUID) -> Workspace | None: ...

    async def get_by_key(self, org_id: UUID, idempotency_key: str) -> Workspace | None: ...

    async def update(self, workspace: Workspace) -> Workspace: ...

    async def list_for_project(
        self,
        org_id: UUID,
        project_id: UUID,
        *,
        include_deleted: bool,
        limit: int,
        exclude_images: Collection[ImageKey] | None = None,
    ) -> list[Workspace]: ...

    async def latest_for_architecture(
        self, org_id: UUID, architecture_id: UUID, *, statuses: Collection[WorkspaceStatus]
    ) -> list[Workspace]: ...

    async def count_active(
        self,
        org_id: UUID,
        *,
        images: Collection[ImageKey] | None = None,
        exclude_images: Collection[ImageKey] | None = None,
    ) -> int: ...


class TerminalTicketRepository(Protocol):
    async def insert(self, ticket: TerminalTicket) -> TerminalTicket: ...

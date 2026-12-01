"""Repository ports for git integration."""

from typing import Any, Protocol
from uuid import UUID

from app.modules.git_integration.domain.entities import CiSync, Repository
from app.shared.pagination import CursorKey


class GitStore(Protocol):
    async def binding_for_architecture(self, org_id: UUID, architecture_id: UUID) -> Repository | None: ...

    async def get_repository(self, org_id: UUID, repository_id: UUID) -> Repository | None: ...

    async def find_repository(
        self, project_id: UUID, provider: str, full_name: str, root_path: str
    ) -> Repository | None: ...

    async def insert_repository(self, repository: Repository) -> None: ...

    async def update_repository(self, repository: Repository) -> None: ...

    async def insert_sync(self, sync: CiSync) -> None: ...

    async def update_sync(self, sync: CiSync) -> None: ...

    async def get_sync(self, sync_id: UUID) -> CiSync | None: ...

    async def list_syncs(
        self, org_id: UUID, repository_id: UUID, *, after: CursorKey | None, limit: int
    ) -> list[CiSync]: ...

    async def write_event(
        self,
        org_id: UUID,
        event_type: str,
        sync_id: UUID,
        architecture_id: UUID | None,
        payload: dict[str, Any],
    ) -> None: ...


__all__ = ["GitStore"]

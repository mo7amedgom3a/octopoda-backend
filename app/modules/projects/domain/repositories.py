"""Repository ports (Protocols) implemented in infrastructure.

Two aggregates, each read within its own scope: a project by id or by slug inside an org, an
architecture by id or by slug inside a project. Tenancy is resolved by the caller before a
repository is asked for anything, so these ports stay free of authorization.
"""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from app.modules.projects.domain.entities import Architecture, Project
from app.shared.pagination import CursorKey


@dataclass(frozen=True, slots=True)
class ProjectFilter:
    """Selection criteria for a project list; ordering and paging stay keyword arguments."""

    include_archived: bool = False
    #: Token allow-list. ``None`` means "every project in the org".
    project_ids: tuple[UUID, ...] | None = None


@dataclass(frozen=True, slots=True)
class ArchitectureFilter:
    include_archived: bool = False


class ProjectRepository(Protocol):
    async def get(self, project_id: UUID) -> Project | None: ...

    async def get_by_slug(self, org_id: UUID, slug: str) -> Project | None: ...

    async def find(
        self, org_id: UUID, flt: ProjectFilter, *, after: CursorKey | None, limit: int
    ) -> list[Project]: ...

    async def create(self, project: Project) -> Project: ...

    async def update(self, project: Project) -> Project: ...


class ArchitectureRepository(Protocol):
    async def get(self, architecture_id: UUID) -> Architecture | None: ...

    async def get_by_slug(self, project_id: UUID, slug: str) -> Architecture | None: ...

    async def find(
        self, project_id: UUID, flt: ArchitectureFilter, *, after: CursorKey | None, limit: int
    ) -> list[Architecture]: ...

    async def create(self, architecture: Architecture) -> Architecture: ...

    async def update(self, architecture: Architecture) -> Architecture: ...

"""Public contract of this module: facade Protocol + DTOs other modules may import.

``warehouse`` (and later ``layout``, ``versions``, ``terraform``, ``mcp``) ask this module one
question: *which org and project does this architecture belong to, and is it still active?* They
depend on this file only — never on the projects domain, application or infrastructure.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.modules.projects.domain.value_objects import Environment
from app.shared.vocabulary import Provider


@dataclass(frozen=True, slots=True)
class ArchitectureScopeDTO:
    """Tenant and metadata for one architecture.

    ``archived`` is included so a caller can refuse graph writes without making a second call; the
    scope itself is returned for archived architectures too (it is a tenancy lookup, not a
    mutability check).
    """

    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    provider: Provider
    region: str
    environment: Environment
    archived: bool


class ProjectsFacade(Protocol):
    """Narrow surface other modules are allowed to use."""

    async def get_architecture_scope(
        self, org_id: UUID, architecture_id: UUID
    ) -> ArchitectureScopeDTO | None: ...


@dataclass(frozen=True, slots=True)
class ArchitectureListingDTO:
    """One architecture of an org with its project's name (dashboards, org-wide lists)."""

    architecture_id: UUID
    project_id: UUID
    project_name: str
    name: str
    provider: Provider
    region: str
    environment: Environment
    created_at: datetime
    archived: bool


class ProjectsDirectory(Protocol):
    """Org-wide read for callers that already resolved the org (the insights module).

    ``project_ids`` narrows to those projects (a project-pinned token); ``None`` means all.
    """

    async def org_architectures(
        self, org_id: UUID, *, project_ids: Sequence[UUID] | None, include_archived: bool = False
    ) -> list[ArchitectureListingDTO]: ...

    async def project_count(self, org_id: UUID, *, project_ids: Sequence[UUID] | None) -> int: ...

"""Public contract of this module: facade Protocol + DTOs other modules may import.

``warehouse`` (and later ``layout``, ``versions``, ``terraform``, ``mcp``) ask this module one
question: *which org and project does this architecture belong to, and is it still active?* They
depend on this file only — never on the projects domain, application or infrastructure.
"""

from dataclasses import dataclass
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

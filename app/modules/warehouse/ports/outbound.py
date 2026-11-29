"""Protocols this module needs from other modules (implemented in ``adapters/``).

The import contract only lets ``adapters/`` touch another module's ``ports.inbound``, so the
warehouse keeps its own plain snapshot shape (:mod:`..domain.catalog`) and the adapters map into it.
The snapshot lives in the domain because the validators (which may not import ``ports``) decide
containment and edge rules from it.
"""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from app.modules.warehouse.domain.catalog import KindSnapshot
from app.shared.vocabulary import ActorRef

__all__ = ["CatalogKindLookup", "KindSnapshot", "ProjectsScope", "VersionRecord", "VersionsPort"]


class CatalogKindLookup(Protocol):
    """``CatalogPort.get_kind`` behind a per-request cache (one call per distinct kind)."""

    async def get(self, type_key: str) -> KindSnapshot | None: ...


class ProjectsScope(Protocol):
    """The one projects question ``propose()`` needs when it did not come through HTTP."""

    async def project_for(self, org_id: UUID, architecture_id: UUID) -> UUID | None: ...


@dataclass(frozen=True, slots=True)
class VersionRecord:
    """One applied change set, frozen as a version (manifest = id → revision id)."""

    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    graph_revision: int
    graph_hash: str
    change_set_id: UUID
    components: dict[UUID, UUID]
    connections: dict[UUID, UUID]
    actor: ActorRef
    message: str


class VersionsPort(Protocol):
    """The versions module freezes the snapshot; the warehouse never reads its tables."""

    async def record_version(self, record: VersionRecord) -> UUID | None: ...

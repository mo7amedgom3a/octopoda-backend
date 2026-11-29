"""Data transfer objects returned by versions use cases."""

from dataclasses import dataclass, field
from uuid import UUID

from app.modules.versions.domain.entities import Version
from app.modules.versions.ports.outbound import RevisionDoc


@dataclass(frozen=True, slots=True)
class ArchitectureScope:
    org_id: UUID
    project_id: UUID
    architecture_id: UUID


@dataclass(frozen=True, slots=True)
class VersionPage:
    data: tuple[Version, ...]
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class VersionView:
    version: Version
    components: tuple[RevisionDoc, ...]
    connections: tuple[RevisionDoc, ...]


@dataclass(frozen=True, slots=True)
class ManifestDiff:
    added: tuple[UUID, ...] = ()
    changed: tuple[UUID, ...] = ()
    removed: tuple[UUID, ...] = ()


@dataclass(frozen=True, slots=True)
class VersionDiff:
    from_seq: int
    to_seq: int
    components: ManifestDiff = field(default_factory=ManifestDiff)
    connections: ManifestDiff = field(default_factory=ManifestDiff)


@dataclass(frozen=True, slots=True)
class RestoreView:
    proposal_id: UUID
    change_set_id: UUID
    ops: int

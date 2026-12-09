"""Public contract of the versions module.

The warehouse is the only caller: on every apply it hands over a finished manifest and graph hash,
so a version is a side effect of the change set that produced it — in the same transaction.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from app.shared.vocabulary import ActorRef


@dataclass(frozen=True, slots=True)
class VersionRecord:
    """What the warehouse knows at apply time: the graph as pointers to immutable revisions."""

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


@dataclass(frozen=True, slots=True)
class VersionDTO:
    id: UUID
    architecture_id: UUID
    seq: int
    label: str
    graph_revision: int
    status: str
    created_at: datetime
    #: The git commit this version came from or was pushed as (GI-4), when linked.
    source_commit: str | None = None


@dataclass(frozen=True, slots=True)
class RevisionSlice:
    """One immutable document a version points at (component or connection)."""

    revision_id: UUID
    subject_id: UUID
    subject_type: str
    document: dict[str, Any]


@dataclass(frozen=True, slots=True)
class VersionSnapshotDTO:
    """A version with its documents resolved: what the exporter renders."""

    version: VersionDTO
    parent_version_id: UUID | None
    graph_revision: int
    graph_hash: str
    components: list[RevisionSlice]
    connections: list[RevisionSlice]


class VersionsPort(Protocol):
    async def record_version(self, record: VersionRecord) -> VersionDTO: ...


class VersionSnapshots(Protocol):
    """Read a version for a caller that has already authorized itself (the exporter)."""

    async def snapshot(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID
    ) -> VersionSnapshotDTO | None: ...


class VersionCommits(Protocol):
    """Version ↔ commit linkage for the git loop (a caller that already authorized itself)."""

    async def latest(self, org_id: UUID, architecture_id: UUID) -> VersionDTO | None:
        """The newest version (the head the export compares with), or ``None``."""
        ...

    async def link_commit(self, org_id: UUID, architecture_id: UUID, version_id: UUID, sha: str) -> bool:
        """Set ``source_commit`` once; ``False`` when the version is unknown or already linked."""
        ...

    async def revision_of(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> int | None:
        """The graph revision a version froze (``None`` when unknown or another tenant's)."""
        ...


class VersionLookup(Protocol):
    """Resolve a version reference for a caller that already authorized itself.

    ``ref`` is a public id (``ver_…``), a sequence number (``"3"``) or a label-style ``"v3"``.
    ``None`` when it does not parse or names no version of that architecture (callers answer 404).
    """

    async def resolve(self, org_id: UUID, architecture_id: UUID, ref: str) -> VersionDTO | None: ...


@dataclass(frozen=True, slots=True)
class VersionHeadDTO:
    """The newest version of one architecture, with the subjects it contains."""

    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    version_id: UUID
    seq: int
    label: str
    created_at: datetime
    component_ids: frozenset[UUID] = field(default_factory=frozenset)
    connection_ids: frozenset[UUID] = field(default_factory=frozenset)


class VersionHeads(Protocol):
    """Cross-tenant read for background jobs only (evidence auto-scan), never for a request.

    Returns each architecture's newest version when it was created inside the window
    ``(created_after, created_before]`` (a "quiet" head: nothing newer arrived since).
    """

    async def quiet_heads(
        self, *, created_after: datetime, created_before: datetime, limit: int
    ) -> list[VersionHeadDTO]: ...


@dataclass(frozen=True, slots=True)
class VersionSummaryDTO:
    """A ready version with who made it (dashboards)."""

    id: UUID
    architecture_id: UUID
    seq: int
    label: str
    message: str
    created_at: datetime
    created_by: ActorRef


class VersionStats(Protocol):
    """Batched reads for callers that already resolved the org (the insights module)."""

    async def latest(
        self, org_id: UUID, architecture_ids: Sequence[UUID]
    ) -> dict[UUID, VersionSummaryDTO]: ...

    async def count_since(self, org_id: UUID, architecture_ids: Sequence[UUID], since: datetime) -> int: ...

    async def recent(self, org_id: UUID, architecture_id: UUID, *, limit: int) -> list[VersionSummaryDTO]:
        """Newest first."""
        ...

"""Public contract of the versions module.

The warehouse is the only caller: on every apply it hands over a finished manifest and graph hash,
so a version is a side effect of the change set that produced it — in the same transaction.
"""

from dataclasses import dataclass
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

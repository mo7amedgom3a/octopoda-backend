"""Public contract of the versions module.

The warehouse is the only caller: on every apply it hands over a finished manifest and graph hash,
so a version is a side effect of the change set that produced it — in the same transaction.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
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


class VersionsPort(Protocol):
    async def record_version(self, record: VersionRecord) -> VersionDTO: ...

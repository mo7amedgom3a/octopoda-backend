"""Repository ports (Protocols) implemented in :mod:`..infrastructure.repositories`.

Tenancy is resolved by the caller before a repository is asked for anything, but reads still pass
``org_id`` so a mistyped architecture id can never cross a tenant boundary. The repository layer
holds no business rules: the service decides what a row may become.

``OutboxMessage`` is the domain-side shape of an outbox row; the infrastructure maps it to
``core.outbox_events`` (the domain may not import ``app.core``).
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID

from app.modules.warehouse.domain.entities import (
    ChangeSet,
    Component,
    ComponentRevision,
    Conflict,
    Connection,
    ConnectionRevision,
    GraphHead,
    Proposal,
    ProvenanceRecord,
    RevisionEntry,
)
from app.shared.pagination import CursorKey


@dataclass(frozen=True, slots=True)
class LiveGraph:
    """The head graph, keyed by UUID: the input to planning and validation."""

    components: dict[UUID, Component]
    connections: dict[UUID, Connection]


@dataclass(frozen=True, slots=True)
class OutboxMessage:
    """One row for ``core.outbox_events``, written in the same transaction as the state change."""

    org_id: UUID
    event_type: str
    aggregate_type: str
    aggregate_id: UUID
    payload: dict[str, Any] = field(default_factory=dict)
    architecture_id: UUID | None = None
    revision: int | None = None


class GraphRepository(Protocol):
    """The head, its revision counter and the content-addressed history."""

    async def ensure_head(self, org_id: UUID, architecture_id: UUID) -> None: ...

    async def head(self, org_id: UUID, architecture_id: UUID) -> GraphHead | None: ...

    async def claim_revision(self, architecture_id: UUID, base_revision: int) -> int | None:
        """Atomically claim ``base_revision + 1``; ``None`` means the base is stale."""

    async def update_head(self, architecture_id: UUID, *, graph_hash: str, change_set_id: UUID) -> None: ...

    async def load_live_graph(self, org_id: UUID, architecture_id: UUID) -> LiveGraph: ...

    async def get_component(
        self, org_id: UUID, architecture_id: UUID, component_id: UUID
    ) -> Component | None: ...

    async def get_connection(
        self, org_id: UUID, architecture_id: UUID, connection_id: UUID
    ) -> Connection | None: ...

    async def save_component(self, component: Component) -> None: ...

    async def save_connection(self, connection: Connection) -> None: ...

    async def load_revisions(
        self, org_id: UUID, architecture_id: UUID, revision_ids: Sequence[UUID]
    ) -> list[ComponentRevision | ConnectionRevision]: ...

    async def store_component_revision(self, revision: ComponentRevision) -> UUID: ...

    async def store_connection_revision(self, revision: ConnectionRevision) -> UUID: ...

    async def append_revision(self, entry: RevisionEntry) -> None: ...

    async def revision(self, architecture_id: UUID, revision: int) -> RevisionEntry | None: ...

    async def write_outbox(self, message: OutboxMessage) -> None: ...

    async def changed_paths_since(
        self, org_id: UUID, architecture_id: UUID, base_revision: int
    ) -> list[str]: ...


class ChangeSetRepository(Protocol):
    async def get(self, change_set_id: UUID) -> ChangeSet | None: ...

    async def get_by_key(self, org_id: UUID, idempotency_key: str) -> ChangeSet | None: ...

    async def insert(self, change_set: ChangeSet) -> ChangeSet: ...

    async def update(self, change_set: ChangeSet) -> ChangeSet: ...


class ProvenanceRepository(Protocol):
    async def list_for_subject(
        self, org_id: UUID, architecture_id: UUID, subject_id: UUID
    ) -> list[ProvenanceRecord]: ...

    async def list_for_subjects(
        self, org_id: UUID, architecture_id: UUID, subject_ids: Sequence[UUID]
    ) -> list[ProvenanceRecord]: ...

    async def upsert_many(self, records: Sequence[ProvenanceRecord]) -> None: ...


class ProposalRepository(Protocol):
    async def get(self, proposal_id: UUID) -> Proposal | None: ...

    async def get_by_change_set(self, org_id: UUID, change_set_id: UUID) -> Proposal | None: ...

    async def insert(self, proposal: Proposal) -> Proposal: ...

    async def update(self, proposal: Proposal) -> Proposal: ...

    async def find(
        self,
        org_id: UUID,
        architecture_id: UUID,
        *,
        after: CursorKey | None,
        limit: int,
    ) -> list[Proposal]: ...


class ConflictRepository(Protocol):
    async def insert_many(self, conflicts: Sequence[Conflict]) -> None: ...

    async def list_for_change_set(self, change_set_id: UUID) -> list[Conflict]: ...

    async def update_many(self, conflicts: Sequence[Conflict]) -> None: ...

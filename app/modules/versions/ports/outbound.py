"""Protocols this module needs from other modules (implemented in ``adapters/``).

A version stores *pointers* to immutable revision documents; rebuilding one or restoring it needs
the warehouse to resolve those pointers, and restoring is a **proposal**, never an apply.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from app.shared.authz import ActorContext


@dataclass(frozen=True, slots=True)
class GraphNode:
    id: UUID
    revision_id: UUID | None
    document: dict[str, Any]


@dataclass(frozen=True, slots=True)
class GraphEdge:
    id: UUID
    revision_id: UUID | None
    document: dict[str, Any]


@dataclass(frozen=True, slots=True)
class CurrentGraph:
    architecture_id: UUID
    revision: int
    components: dict[UUID, GraphNode]
    connections: dict[UUID, GraphEdge]


@dataclass(frozen=True, slots=True)
class RevisionDoc:
    revision_id: UUID
    subject_id: UUID
    subject_type: str
    document: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ProposalRef:
    proposal_id: UUID
    change_set_id: UUID
    status: str


class WarehouseReader(Protocol):
    async def current_graph(self, org_id: UUID, architecture_id: UUID) -> CurrentGraph | None: ...

    async def revisions(
        self, org_id: UUID, architecture_id: UUID, revision_ids: Sequence[UUID]
    ) -> list[RevisionDoc]: ...

    async def propose(
        self,
        actor: ActorContext,
        org_id: UUID,
        architecture_id: UUID,
        *,
        base_revision: int,
        title: str,
        rationale: str | None,
        ops: list[dict[str, Any]],
    ) -> ProposalRef | None: ...

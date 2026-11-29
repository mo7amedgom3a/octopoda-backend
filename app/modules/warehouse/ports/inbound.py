"""Public contract of this module: ``WarehousePort`` + DTOs other modules may import.

Other modules (agents, mcp, dsl, terraform, evidence, versions, ui_schema, layout) depend on this
file only — never on the warehouse domain, application or infrastructure. Internal callers work
with ``UUID`` ids; the HTTP layer renders public ``cmp_…``/``edg_…`` ids at the edge.

Tenancy is an explicit argument on every method: a caller passes the ``org_id`` it already resolved
and gets ``None`` instead of another tenant's graph.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from app.shared.authz import ActorContext


@dataclass(frozen=True, slots=True)
class ComponentDTO:
    id: UUID
    handle: str
    name: str
    kind: str
    canonical_kind: str | None
    category: str | None
    parent_id: UUID | None
    owned_by_id: UUID | None
    overrides: dict[str, Any]
    injected: dict[str, Any]
    tags: dict[str, str]
    ownership: dict[str, Any] | None
    source_refs: list[dict[str, Any]]
    extensions: dict[str, Any]
    lifecycle: str
    revision: UUID | None


@dataclass(frozen=True, slots=True)
class EdgeDTO:
    id: UUID
    from_id: UUID
    to_id: UUID
    intent: str
    protocol: str | None
    port: int | None
    actions: tuple[str, ...]
    config: dict[str, Any]
    revision: UUID | None = None


@dataclass(frozen=True, slots=True)
class GraphDTO:
    architecture_id: UUID
    revision: int
    components: dict[UUID, ComponentDTO]
    connections: dict[UUID, EdgeDTO]


@dataclass(frozen=True, slots=True)
class ValidationResultDTO:
    ok: bool
    current_revision: int
    issues: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class RevisionDocumentDTO:
    """One immutable component/connection revision, as stored in ``warehouse.*_revisions``."""

    revision_id: UUID
    subject_id: UUID
    subject_type: str
    document: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ProposalDraft:
    """What an agent or the import produces: a change set it may not apply itself."""

    base_revision: int
    title: str
    ops: list[dict[str, Any]]
    source: str = "agent"
    rationale: str | None = None


@dataclass(frozen=True, slots=True)
class ProposalRef:
    proposal_id: UUID
    change_set_id: UUID
    status: str


class WarehousePort(Protocol):
    """Read the graph, dry-run a change set, and propose — never apply."""

    async def get_graph(self, org_id: UUID, architecture_id: UUID) -> GraphDTO | None: ...

    async def get_component(
        self, org_id: UUID, architecture_id: UUID, component_id: UUID
    ) -> ComponentDTO | None: ...

    async def query_components(
        self,
        org_id: UUID,
        architecture_id: UUID,
        *,
        kind: str | None = None,
        handle_prefix: str | None = None,
        limit: int = 50,
    ) -> list[ComponentDTO]: ...

    async def validate(
        self,
        org_id: UUID,
        architecture_id: UUID,
        ops: Sequence[dict[str, Any]],
    ) -> ValidationResultDTO: ...

    async def blast_radius(
        self, org_id: UUID, architecture_id: UUID, component_ids: Sequence[UUID]
    ) -> set[UUID]: ...

    async def load_revisions(
        self, org_id: UUID, architecture_id: UUID, revision_ids: Sequence[UUID]
    ) -> list[RevisionDocumentDTO]:
        """Resolve content-addressed revision ids (versions rebuild a graph from a manifest)."""

    async def propose(
        self,
        actor: ActorContext,
        org_id: UUID,
        architecture_id: UUID,
        draft: ProposalDraft,
    ) -> ProposalRef | None: ...

    async def proposal_for_change_set(self, org_id: UUID, change_set_id: UUID) -> ProposalRef | None:
        """Resolve the proposal an importer created, so a job can report its ``proposalId``."""

"""Public contract of this module: ``WarehousePort`` + DTOs other modules may import.

Other modules (agents, mcp, dsl, terraform, evidence, versions, ui_schema, layout) depend on this
file only — never on the warehouse domain, application or infrastructure. Internal callers work
with ``UUID`` ids; the HTTP layer renders public ``cmp_…``/``edg_…`` ids at the edge.

Tenancy is an explicit argument on every method: a caller passes the ``org_id`` it already resolved
and gets ``None`` instead of another tenant's graph.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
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
class ProposalPreviewDTO:
    """The graph a proposal would produce (dry-run; nothing is written)."""

    proposal_id: UUID
    architecture_id: UUID
    base_revision: int
    revision: int
    graph: GraphDTO


@dataclass(frozen=True, slots=True)
class ProposalDraft:
    """What an agent or the import produces: a change set it may not apply itself."""

    base_revision: int
    title: str
    ops: list[dict[str, Any]]
    source: str = "agent"
    rationale: str | None = None
    #: A retried caller (a durable agent run) gets the proposal it already created back.
    idempotency_key: str | None = None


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

    async def proposal_preview(self, org_id: UUID, proposal_id: UUID) -> ProposalPreviewDTO | None:
        """Plan a proposal against the current head without applying it (impact pricing)."""


@dataclass(frozen=True, slots=True)
class ChangeSetOutcomeDTO:
    """The result of a canvas submit or dry run. ``http_status`` mirrors the change-set route."""

    applied: bool
    status: str  # applied | rejected | conflicted | validated (dry run)
    http_status: int
    current_revision: int | None
    revision: int | None = None
    change_set_id: UUID | None = None
    component_ids: dict[str, UUID] = field(default_factory=dict)  # tempId → id
    connection_ids: dict[str, UUID] = field(default_factory=dict)
    issues: tuple[dict[str, Any], ...] = ()  # camelCase, ``path`` = /ops/{i}/…
    error_code: str | None = None
    message: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    source_ref: str | None = None


@dataclass(frozen=True, slots=True)
class ProvenanceDTO:
    path: str
    authority: str
    source: str
    ref: str | None
    change_set_id: UUID
    revision: int
    actor: dict[str, Any]
    recorded_at: datetime


class ChangeSetPort(Protocol):
    """Submit ops as a change set on behalf of a **person** (the canvas). Not given to agents/MCP:
    they only have ``WarehousePort`` (read/validate/propose). Every rule of the change-set route
    applies: role/scope, baseRevision (409 when stale), Idempotency-Key replay, stored rejections."""

    async def submit(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        archived: bool,
        base_revision: int,
        ops: Sequence[dict[str, Any]],
        source_ref: str | None,
        idempotency_key: str,
    ) -> ChangeSetOutcomeDTO: ...

    async def dry_run(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        archived: bool,
        base_revision: int,
        ops: Sequence[dict[str, Any]],
    ) -> ChangeSetOutcomeDTO: ...

    async def replay(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        idempotency_key: str,
    ) -> ChangeSetOutcomeDTO | None:
        """The stored outcome for an Idempotency-Key (``source_ref`` set), or ``None`` if unused."""
        ...

    async def provenance(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        component_id: UUID,
    ) -> list[ProvenanceDTO]: ...


class ProposalStats(Protocol):
    """Batched read for callers that already resolved the org (the insights module)."""

    async def open_counts(self, org_id: UUID, architecture_ids: Sequence[UUID]) -> dict[UUID, int]:
        """Open proposals per architecture (architectures with none are absent)."""
        ...

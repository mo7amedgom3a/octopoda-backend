"""Protocols this module needs from other modules (implemented in ``adapters/``).

``ui_schema`` is a projection: it reads the graph (warehouse), the kind contracts (catalog) and the
shared layout (layout), then composes one document for the canvas. It stores nothing.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from app.shared.authz import ActorContext


@dataclass(frozen=True, slots=True)
class GraphNode:
    id: UUID
    handle: str
    name: str
    kind: str
    parent_id: UUID | None
    overrides: dict[str, Any]
    injected: dict[str, Any]
    lifecycle: str
    owned_by_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class GraphEdge:
    id: UUID
    from_id: UUID
    to_id: UUID
    intent: str
    actions: tuple[str, ...] = ()
    protocol: str | None = None
    port: int | None = None


@dataclass(frozen=True, slots=True)
class GraphSnapshot:
    architecture_id: UUID
    revision: int
    nodes: dict[UUID, GraphNode]
    edges: dict[UUID, GraphEdge]


@dataclass(frozen=True, slots=True)
class KindView:
    """The catalog facts a renderer needs: shape, defaults, hints, icon."""

    type_key: str
    display_name: str
    shape: str
    icon_url: str | None
    is_container: bool
    defaults: dict[str, Any]
    json_schema: dict[str, Any] | None
    ui_hints: dict[str, Any]
    allowed_parents: tuple[str, ...] = ()
    #: Outbound connection rules: target type key → allowed intents.
    connections: dict[str, tuple[str, ...]] = field(default_factory=dict)
    companions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LayoutView:
    nodes: dict[str, Any]
    edges: dict[str, Any]
    viewport: dict[str, Any]
    revision: int = 0


class GraphReader(Protocol):
    async def snapshot(self, org_id: UUID, architecture_id: UUID) -> GraphSnapshot | None: ...


class KindReader(Protocol):
    async def get(self, type_key: str) -> KindView | None: ...


class LayoutReader(Protocol):
    async def layout(self, org_id: UUID, architecture_id: UUID, view_id: str) -> LayoutView | None: ...


class KindCatalog(KindReader, Protocol):
    async def all(self) -> list[KindView]:
        """Every kind (without JSON Schemas), for reverse lookups such as allowed child kinds."""
        ...


# --- writes (actions) -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SubmitOutcome:
    applied: bool
    status: str
    http_status: int
    current_revision: int | None
    revision: int | None = None
    change_set_id: UUID | None = None
    temp_ids: dict[str, UUID] = field(default_factory=dict)  # tempId → component/edge id
    issues: tuple[dict[str, Any], ...] = ()
    error_code: str | None = None
    message: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    source_ref: str | None = None


@dataclass(frozen=True, slots=True)
class ProvenanceEntry:
    path: str
    authority: str
    source: str
    ref: str | None
    change_set_id: UUID
    revision: int
    actor: dict[str, Any]
    recorded_at: datetime


class ChangeSubmitter(Protocol):
    """The warehouse change-set pipeline, for people (canvas). Never bypassed."""

    async def submit(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        archived: bool,
        base_revision: int,
        ops: list[dict[str, Any]],
        idempotency_key: str,
        source_ref: str,
    ) -> SubmitOutcome: ...

    async def replay(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        idempotency_key: str,
    ) -> SubmitOutcome | None: ...

    async def dry_run(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        archived: bool,
        base_revision: int,
        ops: list[dict[str, Any]],
    ) -> SubmitOutcome: ...

    async def provenance(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        component_id: UUID,
    ) -> list[ProvenanceEntry]: ...


@dataclass(frozen=True, slots=True)
class Placement:
    x: float
    y: float
    width: float | None = None
    height: float | None = None
    pinned: bool = True


class LayoutWriter(Protocol):
    async def place(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        view_id: str,
        placements: dict[str, Placement],
    ) -> int: ...


@dataclass(frozen=True, slots=True)
class ComponentBadges:
    findings: dict[str, int] = field(default_factory=dict)  # severity → open count, + total
    monthly_cost_cents: int | None = None
    version_id: UUID | None = None


class BadgeReader(Protocol):
    async def badges(self, org_id: UUID, architecture_id: UUID, component_id: UUID) -> ComponentBadges: ...

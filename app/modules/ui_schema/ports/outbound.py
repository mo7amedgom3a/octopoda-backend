"""Protocols this module needs from other modules (implemented in ``adapters/``).

``ui_schema`` is a projection: it reads the graph (warehouse), the kind contracts (catalog) and the
shared layout (layout), then composes one document for the canvas. It stores nothing.
"""

from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID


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


@dataclass(frozen=True, slots=True)
class GraphEdge:
    id: UUID
    from_id: UUID
    to_id: UUID
    intent: str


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


@dataclass(frozen=True, slots=True)
class LayoutView:
    nodes: dict[str, Any]
    edges: dict[str, Any]
    viewport: dict[str, Any]


class GraphReader(Protocol):
    async def snapshot(self, org_id: UUID, architecture_id: UUID) -> GraphSnapshot | None: ...


class KindReader(Protocol):
    async def get(self, type_key: str) -> KindView | None: ...


class LayoutReader(Protocol):
    async def layout(self, org_id: UUID, architecture_id: UUID, view_id: str) -> LayoutView | None: ...

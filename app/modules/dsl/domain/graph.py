"""Neutral graph shape the printer and compiler work on.

Built by adapters from either the warehouse head (``GraphDTO``) or a version snapshot (revision
documents), so the domain never imports another module. Ids are strings (UUIDs as text); only
the fields the DSL owns or needs are kept.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class GraphComponent:
    id: str
    handle: str
    kind: str
    parent_id: str | None = None
    owned_by_id: str | None = None
    overrides: dict[str, Any] = field(default_factory=dict)

    @property
    def is_companion(self) -> bool:
        return self.owned_by_id is not None


@dataclass(frozen=True, slots=True)
class GraphEdge:
    id: str
    from_id: str
    to_id: str
    intent: str
    protocol: str | None = None
    port: int | None = None
    actions: tuple[str, ...] = ()
    config: dict[str, Any] = field(default_factory=dict)


class GraphModel:
    """Live components and edges keyed by id, with a handle index."""

    def __init__(
        self,
        components: Iterable[GraphComponent] = (),
        edges: Iterable[GraphEdge] = (),
        revision: int = 0,
    ) -> None:
        self.components: dict[str, GraphComponent] = {c.id: c for c in components}
        self.edges: dict[str, GraphEdge] = {}
        for edge in edges:
            # Edges to a missing endpoint cannot be printed or diffed; drop them.
            if edge.from_id in self.components and edge.to_id in self.components:
                self.edges[edge.id] = edge
        self.revision = revision
        self.by_handle: dict[str, GraphComponent] = {c.handle: c for c in self.components.values()}

    @staticmethod
    def empty() -> GraphModel:
        return GraphModel()

    def children(self, parent_id: str | None) -> list[GraphComponent]:
        return sorted(
            (c for c in self.components.values() if c.parent_id == parent_id),
            key=lambda c: c.handle,
        )

    def companions_of(self, owner_id: str) -> list[GraphComponent]:
        return [c for c in self.components.values() if c.owned_by_id == owner_id]

    def handle_of(self, component_id: str) -> str | None:
        component = self.components.get(component_id)
        return component.handle if component else None

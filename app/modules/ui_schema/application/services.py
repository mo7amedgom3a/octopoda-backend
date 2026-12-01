"""View use cases: compose the canvas document and the inspector form schema."""

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from app.core.errors import NotFoundError
from app.modules.ui_schema.application import policy
from app.modules.ui_schema.application.form_schema import build_form_schema
from app.modules.ui_schema.application.policy import ViewScope
from app.modules.ui_schema.application.view_models import (
    build_auto_components,
    build_components,
    build_connections,
)
from app.modules.ui_schema.ports.outbound import (
    GraphReader,
    GraphSnapshot,
    KindReader,
    KindView,
    LayoutReader,
)
from app.shared.authz import ActorContext


@dataclass(frozen=True, slots=True)
class ViewResult:
    architecture_id: UUID
    view_id: str
    revision: int
    components: list[dict[str, Any]]
    connections: list[dict[str, Any]]
    viewport: dict[str, Any]
    layout_mode: str = "auto"
    layout_revision: int = 0
    layout_hash: str | None = None
    bounds: dict[str, float] = field(default_factory=dict)
    diagnostics: list[dict[str, Any]] = field(default_factory=list)
    schema_version: str = "2026-11-30"


class ViewService:
    def __init__(
        self,
        graph: GraphReader,
        kinds: KindReader,
        layouts: LayoutReader,
        *,
        auto_layout: bool = True,
        max_nodes: int = 1000,
        max_depth: int = 32,
    ) -> None:
        self._graph = graph
        self._kinds = kinds
        self._layouts = layouts
        self._auto_layout = auto_layout
        self._max_nodes = max_nodes
        self._max_depth = max_depth

    async def view(
        self,
        actor: ActorContext,
        scope: ViewScope,
        *,
        view_id: str = "default",
        layout_mode: str = "auto",
    ) -> ViewResult:
        policy.require_read(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        graph = await self._graph.snapshot(scope.org_id, scope.architecture_id)
        if graph is None:
            raise NotFoundError("Architecture not found", code=policy.ERROR_NOT_FOUND)
        kinds = await self._kinds_for(graph)
        layout = await self._layouts.layout(scope.org_id, scope.architecture_id, view_id)
        mode = "auto" if self._auto_layout and layout_mode != "stored" else "stored"
        if mode == "auto":
            components, resolved = build_auto_components(
                graph,
                kinds,
                layout,
                max_nodes=self._max_nodes,
                max_depth=self._max_depth,
            )
            return ViewResult(
                architecture_id=graph.architecture_id,
                view_id=view_id,
                revision=graph.revision,
                components=components,
                connections=build_connections(graph),
                viewport=(layout.viewport if layout is not None else {}),
                layout_mode=mode,
                layout_revision=layout.revision if layout is not None else 0,
                layout_hash=resolved.layout_hash,
                bounds=resolved.bounds,
                diagnostics=resolved.diagnostics,
            )
        return ViewResult(
            architecture_id=graph.architecture_id,
            view_id=view_id,
            revision=graph.revision,
            components=build_components(graph, kinds, layout),
            connections=build_connections(graph),
            viewport=(layout.viewport if layout is not None else {}),
            layout_mode=mode,
            layout_revision=layout.revision if layout is not None else 0,
        )

    async def form_schema(self, actor: ActorContext, scope: ViewScope, type_key: str) -> dict[str, Any]:
        policy.require_read(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        kind = await self._kinds.get(type_key)
        if kind is None:
            raise NotFoundError(f"Unknown kind {type_key!r}", code=policy.ERROR_NOT_FOUND)
        return build_form_schema(kind)

    async def _kinds_for(self, graph: GraphSnapshot) -> dict[str, KindView]:
        found: dict[str, KindView] = {}
        for kind_key in sorted({node.kind for node in graph.nodes.values()}):
            kind = await self._kinds.get(kind_key)
            if kind is not None:
                found[kind_key] = kind
        return found

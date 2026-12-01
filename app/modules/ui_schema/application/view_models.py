"""Component view models: the ``DynamicComponent`` the canvas renders.

``resource`` is the **effective** configuration (catalog defaults ⊕ overrides ⊕ injected) — the one
rule from the module README that matters most: a renderer never has to know how configuration
layers combine. ``ui`` prefers the shared layout and falls back to the catalog's default size/color,
so a component that has never been dragged still renders correctly.
"""

from collections import defaultdict
from typing import Any
from uuid import UUID

from app.core.ids import IdPrefix, encode
from app.modules.ui_schema.application.auto_layout import (
    MAX_DEPTH,
    MAX_NODES,
    LayoutResult,
    ResolvedNode,
    resolve_layout,
)
from app.modules.ui_schema.ports.outbound import GraphNode, GraphSnapshot, KindView, LayoutView

#: Rendered when neither the layout nor the catalog says otherwise.
DEFAULT_SIZE = {"width": 240, "height": 120}
DEFAULT_EDGES = {"left": True, "right": True, "top": True, "bottom": True}


def build_components(
    graph: GraphSnapshot,
    kinds: dict[str, KindView],
    layout: LayoutView | None,
) -> list[dict[str, Any]]:
    """One ``DynamicComponent`` per live node, in handle order (stable for tests and diffs)."""
    children: dict[UUID, list[str]] = defaultdict(list)
    for node in graph.nodes.values():
        if node.parent_id is not None:
            children[node.parent_id].append(encode(IdPrefix.COMPONENT, node.id))

    components: list[dict[str, Any]] = []
    for node in sorted(graph.nodes.values(), key=lambda item: item.handle):
        kind = kinds.get(node.kind)
        components.append(_component(node, kind, layout, sorted(children[node.id])))
    return components


def build_auto_components(
    graph: GraphSnapshot,
    kinds: dict[str, KindView],
    layout: LayoutView | None,
    *,
    max_nodes: int = MAX_NODES,
    max_depth: int = MAX_DEPTH,
) -> tuple[list[dict[str, Any]], LayoutResult]:
    """Backend-owned geometry: packed, collision-free components plus layout metadata."""
    result = resolve_layout(graph, kinds, layout, max_nodes=max_nodes, max_depth=max_depth)
    children: dict[UUID, list[str]] = defaultdict(list)
    for node in graph.nodes.values():
        if node.parent_id is not None:
            children[node.parent_id].append(encode(IdPrefix.COMPONENT, node.id))

    components: list[dict[str, Any]] = []
    for node in sorted(graph.nodes.values(), key=lambda item: item.handle):
        kind = kinds.get(node.kind)
        resolved = result.nodes.get(node.id)
        if resolved is None:
            # Too-many-nodes/cycle fallback: keep the component visible rather than dropping it.
            components.append(_component(node, kind, layout, sorted(children[node.id])))
            continue
        components.append(_resolved_component(node, kind, resolved, sorted(children[node.id])))
    return components, result


def build_connections(graph: GraphSnapshot) -> list[dict[str, Any]]:
    return [
        {
            "id": encode(IdPrefix.EDGE, edge.id),
            "fromId": encode(IdPrefix.COMPONENT, edge.from_id),
            "toId": encode(IdPrefix.COMPONENT, edge.to_id),
            "intent": edge.intent,
            "label": edge.intent,
        }
        for edge in sorted(graph.edges.values(), key=lambda item: (item.from_id, item.to_id))
    ]


def effective_resource(node: GraphNode, kind: KindView | None) -> dict[str, Any]:
    """defaults ⊕ overrides ⊕ injected — later layers win, one level deep (Terraform attributes)."""
    resource: dict[str, Any] = dict(kind.defaults) if kind is not None else {}
    resource.update(node.overrides)
    resource.update(node.injected)
    return resource


def _component(
    node: GraphNode,
    kind: KindView | None,
    layout: LayoutView | None,
    child_ids: list[str],
) -> dict[str, Any]:
    component_id = encode(IdPrefix.COMPONENT, node.id)
    placed = (layout.nodes.get(component_id) if layout is not None else None) or {}
    hints = kind.ui_hints if kind is not None else {}

    return {
        "id": component_id,
        "type": _shape(kind, hints),
        "ui": {
            "edges": placed.get("edges") or DEFAULT_EDGES,
            "position": placed.get("position") or {"x": 0, "y": 0},
            "size": placed.get("size") or hints.get("defaultSize") or DEFAULT_SIZE,
            "color": placed.get("color") or hints.get("color"),
            "layout": _spacing(placed.get("spacing")),
            "collapsed": bool(placed.get("collapsed", False)),
            "pinned": bool(placed.get("pinned", False)),
        },
        "resource": effective_resource(node, kind),
        "parent": {"parentId": encode(IdPrefix.COMPONENT, node.parent_id)}
        if node.parent_id is not None
        else None,
        "children": {"childIds": child_ids} if child_ids else None,
        "version": str(node.id),
        "handle": node.handle,
        "name": node.name,
        "kind": node.kind,
        "iconUrl": kind.icon_url if kind is not None else None,
        "isContainer": bool(kind.is_container) if kind is not None else False,
        "lifecycle": node.lifecycle,
    }


def _resolved_component(
    node: GraphNode,
    kind: KindView | None,
    resolved: ResolvedNode,
    child_ids: list[str],
) -> dict[str, Any]:
    component_id = encode(IdPrefix.COMPONENT, node.id)
    return {
        "id": component_id,
        "type": _shape(kind, kind.ui_hints if kind is not None else {}),
        "ui": {
            "edges": resolved.edges,
            "position": resolved.position.as_dict(),
            "absolutePosition": resolved.absolute.as_dict(),
            "size": resolved.size.as_dict(),
            "color": resolved.color,
            "layout": {
                "autoMargin": resolved.auto_margin,
                "autoPadding": resolved.auto_padding,
                "margin": resolved.margin,
                "padding": resolved.padding.as_dict(),
                "source": resolved.source,
            },
            "collapsed": resolved.collapsed,
            "pinned": resolved.pinned,
        },
        "resource": effective_resource(node, kind),
        "parent": {"parentId": encode(IdPrefix.COMPONENT, node.parent_id)}
        if node.parent_id is not None
        else None,
        "children": {"childIds": child_ids} if child_ids else None,
        "version": str(node.id),
        "handle": node.handle,
        "name": node.name,
        "kind": node.kind,
        "iconUrl": kind.icon_url if kind is not None else None,
        "isContainer": bool(kind.is_container) if kind is not None else False,
        "lifecycle": node.lifecycle,
    }


def _shape(kind: KindView | None, hints: dict[str, Any]) -> str:
    shape = hints.get("shape")
    if isinstance(shape, str):
        return shape
    return "container" if kind is not None and kind.is_container else "node"


def _spacing(spacing: dict[str, Any] | None) -> dict[str, bool]:
    spacing = spacing or {}
    return {
        "autoMargin": bool(spacing.get("autoMargin", True)),
        "autoPadding": bool(spacing.get("autoPadding", True)),
    }

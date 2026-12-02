"""Deterministic backend-owned canvas geometry.

The resolver is a pure projection over ``(graph, kinds, layout)``. It never persists anything:
pinned nodes keep their stored box, every other node is packed into its parent's content area with
margins/padding, and the resulting hash gives clients a stable identity for the read model.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from app.core.ids import IdPrefix, encode
from app.modules.ui_schema.ports.outbound import GraphNode, GraphSnapshot, KindView, LayoutView

DEFAULT_SIZE = {"width": 240.0, "height": 120.0}
DEFAULT_EDGES = {"left": True, "right": True, "top": True, "bottom": True}
DEFAULT_MARGIN = 24.0
DEFAULT_PADDING = 24.0
DEFAULT_HEADER = 48.0
MIN_WIDTH = 80.0
MIN_HEIGHT = 48.0
MAX_WIDTH = 2_000.0
MAX_HEIGHT = 2_000.0
ROOT_WIDTH = 1_280.0
MAX_NODES = 1_000
MAX_DEPTH = 32


@dataclass(frozen=True, slots=True)
class Point:
    x: float
    y: float

    def as_dict(self) -> dict[str, float]:
        return {"x": self.x, "y": self.y}


@dataclass(frozen=True, slots=True)
class Size:
    width: float
    height: float

    def as_dict(self) -> dict[str, float]:
        return {"width": self.width, "height": self.height}


@dataclass(frozen=True, slots=True)
class Padding:
    top: float = DEFAULT_HEADER
    right: float = DEFAULT_PADDING
    bottom: float = DEFAULT_PADDING
    left: float = DEFAULT_PADDING

    def as_dict(self) -> dict[str, float]:
        return {"top": self.top, "right": self.right, "bottom": self.bottom, "left": self.left}

    @property
    def horizontal(self) -> float:
        return self.left + self.right

    @property
    def vertical(self) -> float:
        return self.top + self.bottom


@dataclass(slots=True)
class ResolvedNode:
    node: GraphNode
    position: Point
    absolute: Point
    size: Size
    margin: float
    padding: Padding
    auto_margin: bool
    auto_padding: bool
    source: str
    pinned: bool
    collapsed: bool
    color: dict[str, Any] | None
    edges: dict[str, bool]


@dataclass(slots=True)
class LayoutResult:
    nodes: dict[UUID, ResolvedNode]
    diagnostics: list[dict[str, Any]]
    bounds: dict[str, float]
    layout_hash: str


@dataclass(slots=True)
class _Subtree:
    node: GraphNode
    size: Size
    padding: Padding
    children: list[tuple[GraphNode, _Subtree, Point]]
    auto_margin: bool
    auto_padding: bool
    margin: float
    pinned: bool
    collapsed: bool
    # Children of a node that is not a container (an RDS instance inside its DB subnet group):
    # a card can't hold them, so they are packed beside it in the nearest container.
    hoisted: list[_Subtree] = field(default_factory=list)


def _with_hoisted(trees: list[_Subtree]) -> list[_Subtree]:
    return [item for tree in trees for item in (tree, *tree.hoisted)]


def resolve_layout(
    graph: GraphSnapshot,
    kinds: dict[str, KindView],
    layout: LayoutView | None,
    *,
    max_nodes: int = MAX_NODES,
    max_depth: int = MAX_DEPTH,
) -> LayoutResult:
    """Resolve every node into a collision-free box (pinned nodes keep their exact box)."""
    diagnostics: list[dict[str, Any]] = []
    nodes = dict(graph.nodes)
    if len(nodes) > max_nodes:
        diagnostics.append(
            _diagnostic(
                "UI_LAYOUT_TOO_MANY_NODES",
                "error",
                f"graph has {len(nodes)} nodes; auto-layout is limited to {max_nodes}",
            )
        )
        nodes = dict(sorted(nodes.items(), key=lambda item: item[1].handle)[:max_nodes])

    by_id = {node_id: node for node_id, node in nodes.items()}
    children: dict[UUID | None, list[GraphNode]] = defaultdict(list)
    for node in sorted(nodes.values(), key=lambda item: (item.handle, str(item.id))):
        parent = node.parent_id if node.parent_id in by_id else None
        if node.parent_id is not None and node.parent_id not in by_id:
            diagnostics.append(
                _diagnostic(
                    "UI_LAYOUT_ORPHAN",
                    "warning",
                    f"{node.handle} references a missing parent; treated as a root",
                    node,
                )
            )
        children[parent].append(node)

    def build(node: GraphNode, depth: int, stack: frozenset[UUID]) -> _Subtree:
        kind = kinds.get(node.kind)
        stored = _stored(layout, node.id)
        auto_margin, auto_padding = _spacing_flags(stored, kind)
        margin = _margin(stored, kind, auto_margin)
        is_container = kind is not None and kind.is_container
        padding = _padding(kind, auto_padding, is_container)
        pinned = bool(stored.get("pinned", False))
        collapsed = bool(stored.get("collapsed", False))
        base = (
            _size(stored.get("size"))
            or _kind_size(kind)
            or Size(DEFAULT_SIZE["width"], DEFAULT_SIZE["height"])
        )
        base = _clamp(base, node, diagnostics)

        if node.id in stack:
            diagnostics.append(_diagnostic("UI_LAYOUT_CYCLE", "error", "cycle in containment graph", node))
            return _Subtree(node, base, padding, [], auto_margin, auto_padding, margin, pinned, collapsed)

        descendants = children.get(node.id, [])
        child_trees: list[_Subtree] = []
        if depth < max_depth:
            child_trees = [build(child, depth + 1, stack | {node.id}) for child in descendants]
        elif descendants:
            diagnostics.append(
                _diagnostic(
                    "UI_LAYOUT_TOO_DEEP",
                    "error",
                    f"{node.handle} exceeds the depth limit of {max_depth}",
                    node,
                )
            )

        hoisted: list[_Subtree] = []
        if not child_trees or not is_container:
            placed: list[tuple[GraphNode, _Subtree, Point]] = []
            size = base
            hoisted = _with_hoisted(child_trees)
        else:
            placed, size = _arrange_children(
                node,
                base,
                _with_hoisted(child_trees),
                padding,
                margin,
                pinned,
                diagnostics,
                layout,
            )

        if collapsed:
            size = Size(base.width, max(MIN_HEIGHT, min(base.height, padding.top)))
        return _Subtree(
            node, size, padding, placed, auto_margin, auto_padding, margin, pinned, collapsed, hoisted
        )

    roots = children.get(None, [])
    root_trees = _with_hoisted([build(node, 0, frozenset()) for node in roots])
    root_spec = [
        _Spec(
            tree.node,
            tree.size,
            tree.margin,
            tree.pinned,
            _point(_stored(layout, tree.node.id).get("position")),
        )
        for tree in root_trees
    ]
    root_boxes, _ = _pack(root_spec, width=ROOT_WIDTH, origin=Point(0, 0), diagnostics=diagnostics)

    resolved: dict[UUID, ResolvedNode] = {}
    for tree in root_trees:
        _emit(tree, root_boxes[tree.node.id], Point(0, 0), resolved, kinds, layout)
    _relative_to_card_parents(resolved, kinds)
    if len(graph.nodes) <= max_nodes:
        for node_id in sorted(set(by_id) - set(resolved), key=str):
            node = by_id[node_id]
            diagnostics.append(_diagnostic("UI_LAYOUT_CYCLE", "error", "cycle in containment graph", node))
    return LayoutResult(
        nodes=resolved,
        diagnostics=diagnostics,
        bounds=_bounds(resolved),
        layout_hash=_hash(resolved, layout.revision if layout is not None else 0),
    )


def _relative_to_card_parents(resolved: dict[UUID, ResolvedNode], kinds: dict[str, KindView]) -> None:
    """A hoisted node keeps `position` relative to its real parent (a card has no padding)."""
    for item in resolved.values():
        parent = resolved.get(item.node.parent_id) if item.node.parent_id is not None else None
        if parent is None:
            continue
        parent_kind = kinds.get(parent.node.kind)
        if parent_kind is None or not parent_kind.is_container:
            item.position = Point(item.absolute.x - parent.absolute.x, item.absolute.y - parent.absolute.y)


def _emit(  # noqa: PLR0917 - serialization reads clearer with explicit inputs
    tree: _Subtree,
    position: Point,
    parent_absolute: Point,
    out: dict[UUID, ResolvedNode],
    kinds: dict[str, KindView],
    layout: LayoutView | None,
) -> None:
    absolute = Point(parent_absolute.x + position.x, parent_absolute.y + position.y)
    kind = kinds.get(tree.node.kind)
    stored = _stored(layout, tree.node.id)
    out[tree.node.id] = ResolvedNode(
        node=tree.node,
        position=position,
        absolute=absolute,
        size=tree.size,
        margin=tree.margin,
        padding=tree.padding,
        auto_margin=tree.auto_margin,
        auto_padding=tree.auto_padding,
        source="stored" if tree.pinned else "auto",
        pinned=tree.pinned,
        collapsed=tree.collapsed,
        color=_color(stored, kind),
        edges=_edges(stored),
    )
    for _child, subtree, child_position in tree.children:
        _emit(
            subtree,
            child_position,
            Point(absolute.x + tree.padding.left, absolute.y + tree.padding.top),
            out,
            kinds,
            layout,
        )


@dataclass(slots=True)
class _Spec:
    node: GraphNode
    size: Size
    margin: float
    pinned: bool
    position: Point | None


def _arrange_children(  # noqa: PLR0917 - one geometry pass reads clearer with explicit inputs
    node: GraphNode,
    base: Size,
    children: list[_Subtree],
    padding: Padding,
    margin: float,
    pinned: bool,
    diagnostics: list[dict[str, Any]],
    layout: LayoutView | None,
) -> tuple[list[tuple[GraphNode, _Subtree, Point]], Size]:
    spec = [
        _Spec(
            child.node,
            child.size,
            child.margin,
            bool(_stored(layout, child.node.id).get("pinned", False)),
            _point(_stored(layout, child.node.id).get("position")),
        )
        for child in children
    ]
    inner_width = max(base.width - padding.horizontal, MIN_WIDTH)
    if not pinned:
        inner_width = max(inner_width, max((item.size.width for item in spec), default=0.0))
    boxes, content = _pack(
        spec,
        width=inner_width,
        origin=Point(0, 0),
        diagnostics=diagnostics,
    )
    width, height = base.width, base.height
    if not pinned:
        width = min(MAX_WIDTH, max(base.width, padding.left + content[0] + padding.right))
        height = min(MAX_HEIGHT, max(base.height, padding.top + content[1] + padding.bottom))
        if width - padding.horizontal > inner_width:
            boxes, content = _pack(
                spec,
                width=width - padding.horizontal,
                origin=Point(0, 0),
                diagnostics=diagnostics,
            )
            height = min(MAX_HEIGHT, max(base.height, padding.top + content[1] + padding.bottom))
    elif content[0] > inner_width or content[1] > base.height - padding.vertical:
        diagnostics.append(
            _diagnostic(
                "UI_LAYOUT_CHILD_OVERFLOW",
                "warning",
                f"{node.handle} is pinned but its children exceed its content area",
                node,
            )
        )
    placed = [(child.node, child, boxes[child.node.id]) for child in children]
    return placed, Size(width, height)


def _pack(  # noqa: PLR0912 - shelf packing has explicit wrap/collision branches
    spec: list[_Spec],
    *,
    width: float,
    origin: Point,
    diagnostics: list[dict[str, Any]],
) -> tuple[dict[UUID, Point], tuple[float, float]]:
    """Shelf-pack unpinned boxes around pinned boxes. Returns boxes and content max x/y."""
    placed_rects: list[tuple[float, float, float, float, UUID]] = []
    boxes: dict[UUID, Point] = {}
    ordered = sorted(spec, key=lambda item: (item.node.handle, str(item.node.id)))
    for item in ordered:
        if not item.pinned:
            continue
        position = item.position or Point(0, 0)
        boxes[item.node.id] = position
        placed_rects.append((position.x, position.y, item.size.width, item.size.height, item.node.id))

    for item in ordered:
        if not item.pinned:
            continue
        position = item.position or Point(0, 0)
        for other in ordered:
            if other.node.id == item.node.id or not other.pinned:
                continue
            other_position = other.position or Point(0, 0)
            if _overlaps(
                (position.x, position.y, item.size.width, item.size.height),
                (other_position.x, other_position.y, other.size.width, other.size.height),
                0,
            ):
                diagnostics.append(
                    _diagnostic(
                        "UI_LAYOUT_PINNED_OVERLAP",
                        "warning",
                        f"{item.node.handle} overlaps pinned {other.node.handle}",
                        item.node,
                    )
                )

    cursor_x = cursor_y = row_height = 0.0
    for item in ordered:
        if item.pinned:
            continue
        if cursor_x > 0 and cursor_x + item.size.width > max(width, item.size.width):
            cursor_x = 0.0
            cursor_y += row_height + item.margin
            row_height = 0.0
        x, y = cursor_x, cursor_y
        for _ in range(200):
            collision = next(
                (
                    rect
                    for rect in placed_rects
                    if _overlaps((x, y, item.size.width, item.size.height), rect[:4], item.margin)
                ),
                None,
            )
            if collision is None:
                break
            x = max(collision[0] + collision[2] + item.margin, x + 1)
            if x + item.size.width > max(width, item.size.width):
                x = 0.0
                y += max(collision[1] + collision[3] + item.margin, row_height + item.margin)
                row_height = 0.0
        boxes[item.node.id] = Point(x + origin.x, y + origin.y)
        placed_rects.append((x, y, item.size.width, item.size.height, item.node.id))
        cursor_x = x + item.size.width + item.margin
        row_height = max(row_height, item.size.height)

    content_x = max((rect[0] + rect[2] for rect in placed_rects), default=0.0)
    content_y = max((rect[1] + rect[3] for rect in placed_rects), default=0.0)
    return boxes, (content_x, content_y)


def _overlaps(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    gap: float,
) -> bool:
    return not (
        a[0] + a[2] + gap <= b[0]
        or b[0] + b[2] + gap <= a[0]
        or a[1] + a[3] + gap <= b[1]
        or b[1] + b[3] + gap <= a[1]
    )


def _stored(layout: LayoutView | None, node_id: UUID) -> dict[str, Any]:
    if layout is None:
        return {}
    found = layout.nodes.get(encode(IdPrefix.COMPONENT, node_id))
    return found if isinstance(found, dict) else {}


def _size(value: Any) -> Size | None:
    if not isinstance(value, dict):
        return None
    try:
        width = float(value["width"])
        height = float(value["height"])
    except (KeyError, TypeError, ValueError):
        return None
    if not math.isfinite(width) or not math.isfinite(height) or width <= 0 or height <= 0:
        return None
    return Size(width, height)


def _point(value: Any) -> Point | None:
    if not isinstance(value, dict):
        return None
    try:
        x = float(value["x"])
        y = float(value["y"])
    except (KeyError, TypeError, ValueError):
        return None
    if not math.isfinite(x) or not math.isfinite(y):
        return None
    return Point(x, y)


def _kind_size(kind: KindView | None) -> Size | None:
    if kind is None:
        return None
    return _size(kind.ui_hints.get("defaultSize"))


def _clamp(size: Size, node: GraphNode, diagnostics: list[dict[str, Any]]) -> Size:
    width = min(MAX_WIDTH, max(MIN_WIDTH, size.width))
    height = min(MAX_HEIGHT, max(MIN_HEIGHT, size.height))
    if (width, height) != (size.width, size.height):
        diagnostics.append(
            _diagnostic(
                "UI_LAYOUT_SIZE_CLAMPED",
                "info",
                f"{node.handle} size clamped to {width:g}x{height:g}",
                node,
            )
        )
    return Size(width, height)


def _layout_hints(kind: KindView | None) -> dict[str, Any]:
    if kind is None:
        return {}
    value = kind.ui_hints.get("layout")
    return value if isinstance(value, dict) else {}


def _spacing_flags(stored: dict[str, Any], kind: KindView | None) -> tuple[bool, bool]:
    spacing = stored.get("spacing")
    spacing = spacing if isinstance(spacing, dict) else {}
    hints = _layout_hints(kind)
    return (
        bool(spacing.get("autoMargin", hints.get("autoMargin", True))),
        bool(spacing.get("autoPadding", hints.get("autoPadding", True))),
    )


def _margin(stored: dict[str, Any], kind: KindView | None, auto: bool) -> float:
    if not auto:
        return 0.0
    spacing = stored.get("spacing")
    spacing = spacing if isinstance(spacing, dict) else {}
    value = spacing.get("margin", _layout_hints(kind).get("margin", DEFAULT_MARGIN))
    return max(0.0, float(value)) if isinstance(value, (int, float)) else DEFAULT_MARGIN


def _padding(kind: KindView | None, auto: bool, container: bool) -> Padding:
    if not container or not auto:
        return Padding(0, 0, 0, 0)
    raw = _layout_hints(kind).get("padding")
    if isinstance(raw, (int, float)):
        return Padding(float(raw), float(raw), float(raw), float(raw))
    if isinstance(raw, dict):
        return Padding(
            float(raw.get("top", DEFAULT_HEADER)),
            float(raw.get("right", DEFAULT_PADDING)),
            float(raw.get("bottom", DEFAULT_PADDING)),
            float(raw.get("left", DEFAULT_PADDING)),
        )
    return Padding()


def _color(stored: dict[str, Any], kind: KindView | None) -> dict[str, Any] | None:
    color = stored.get("color")
    if isinstance(color, dict):
        return color
    if kind is not None and isinstance(kind.ui_hints.get("color"), dict):
        return dict(kind.ui_hints["color"])
    return None


def _edges(stored: dict[str, Any]) -> dict[str, bool]:
    edges = stored.get("edges")
    if isinstance(edges, dict):
        return {side: bool(edges.get(side, True)) for side in ("left", "right", "top", "bottom")}
    return dict(DEFAULT_EDGES)


def _bounds(nodes: dict[UUID, ResolvedNode]) -> dict[str, float]:
    if not nodes:
        return {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0}
    left = min(item.absolute.x for item in nodes.values())
    top = min(item.absolute.y for item in nodes.values())
    right = max(item.absolute.x + item.size.width for item in nodes.values())
    bottom = max(item.absolute.y + item.size.height for item in nodes.values())
    return {"x": left, "y": top, "width": right - left, "height": bottom - top}


def _hash(nodes: dict[UUID, ResolvedNode], revision: int) -> str:
    document = [
        [
            str(node_id),
            item.position.x,
            item.position.y,
            item.absolute.x,
            item.absolute.y,
            item.size.width,
            item.size.height,
            item.margin,
            item.padding.top,
            item.padding.right,
            item.padding.bottom,
            item.padding.left,
            revision,
        ]
        for node_id, item in sorted(nodes.items(), key=lambda pair: str(pair[0]))
    ]
    return "sha256:" + hashlib.sha256(json.dumps(document, separators=(",", ":")).encode("utf-8")).hexdigest()


def _diagnostic(
    code: str,
    level: str,
    message: str,
    node: GraphNode | None = None,
) -> dict[str, Any]:
    return {
        "code": code,
        "level": level,
        "message": message,
        "componentId": encode(IdPrefix.COMPONENT, node.id) if node is not None else None,
    }


__all__ = [
    "DEFAULT_EDGES",
    "DEFAULT_SIZE",
    "LayoutResult",
    "Padding",
    "Point",
    "ResolvedNode",
    "Size",
    "resolve_layout",
]

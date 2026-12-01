"""Graph → canonical ``.octo`` text.

Canonical form (stable across runs, idempotent through ``parse`` → ``print``):

* ``architecture <name>`` header when a name is given, then a blank line.
* Containment tree depth-first; two spaces per level; siblings sorted by handle.
* ``<kind-alias> <handle> [of <owner>] key=value…`` — only **overrides** (catalog defaults are
  never printed), keys sorted, nested objects flattened to dotted keys, ``true`` printed as a
  bare key, other non-scalar values as compact JSON.
* A blank line, then edges sorted by (source, target, intent):
  ``a -> b : intent [action, …] proto:port key=value…``.
* Comments and the ``was`` rename clause are never printed.
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.modules.dsl.domain.graph import GraphComponent, GraphEdge, GraphModel
from app.modules.dsl.domain.kinds import KEYWORD_ARCHITECTURE, KIND_ALIASES
from app.modules.dsl.domain.parser import KEY_SEGMENT_RE, type_word

INDENT = "  "
_BARE_RE = re.compile(r"^[^\s=\[\],\"{}#]+$")


def print_graph(graph: GraphModel, *, architecture_name: str | None = None) -> str:
    lines: list[str] = []
    if architecture_name:
        lines += [f"{KEYWORD_ARCHITECTURE} {architecture_name}", ""]

    roots = sorted(
        (c for c in graph.components.values() if c.parent_id not in graph.components),
        key=lambda c: c.handle,
    )
    children: dict[str, list[GraphComponent]] = {}
    for component in graph.components.values():
        if component.parent_id in graph.components:
            children.setdefault(component.parent_id, []).append(component)

    def emit(component: GraphComponent, depth: int, trail: frozenset[str]) -> None:
        lines.append(INDENT * depth + _node_line(component, graph))
        for child in sorted(children.get(component.id, []), key=lambda c: c.handle):
            if child.id not in trail:  # defensive: never loop on a corrupt parent cycle
                emit(child, depth + 1, trail | {child.id})

    for root in roots:
        emit(root, 0, frozenset({root.id}))

    edges = sorted(
        graph.edges.values(),
        key=lambda e: (graph.handle_of(e.from_id) or "", graph.handle_of(e.to_id) or "", e.intent),
    )
    if edges:
        if lines and lines[-1] != "":
            lines.append("")
        lines.extend(_edge_line(edge, graph) for edge in edges)
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines) + "\n" if lines else ""


def _node_line(component: GraphComponent, graph: GraphModel) -> str:
    parts = [KIND_ALIASES.get(component.kind, component.kind), component.handle]
    if component.owned_by_id is not None:
        owner = graph.handle_of(component.owned_by_id)
        if owner is not None:
            parts += ["of", owner]
    parts += format_attrs(component.overrides)
    return " ".join(parts)


def _edge_line(edge: GraphEdge, graph: GraphModel) -> str:
    parts = [graph.handle_of(edge.from_id) or "", "->", graph.handle_of(edge.to_id) or ""]
    parts += [":", edge.intent]
    if edge.actions:
        parts.append("[" + ", ".join(format_scalar(a) for a in edge.actions) + "]")
    if edge.protocol or edge.port is not None:
        parts.append(f"{edge.protocol or ''}{':' + str(edge.port) if edge.port is not None else ''}")
    parts += format_attrs(edge.config)
    return " ".join(parts)


def representable_key(key: str) -> bool:
    """Can ``key`` appear as a top-level DSL key? (Others are left untouched by compile.)"""
    return bool(KEY_SEGMENT_RE.fullmatch(key))


def format_attrs(values: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for key in sorted(values):
        if not representable_key(key):
            continue
        _flatten(key, values[key], out)
    return out


def _flatten(prefix: str, value: Any, out: list[str]) -> None:
    if isinstance(value, dict) and value and all(isinstance(k, str) and representable_key(k) for k in value):
        for key in sorted(value):
            _flatten(f"{prefix}.{key}", value[key], out)
        return
    if value is True:
        out.append(prefix)
        return
    out.append(f"{prefix}={format_value(value)}")


def format_value(value: Any) -> str:
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return format_scalar(value)


def format_scalar(value: Any) -> str:
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    text = str(value)
    if (
        _BARE_RE.fullmatch(text)
        and type_word(text) == text
        and not isinstance(type_word(text), bool)
        and "->" not in text
        and not text.endswith(":")
        and text != ":"
    ):
        return text
    return json.dumps(text, ensure_ascii=False)

"""``.octo`` document vs current graph → minimal warehouse ``ChangeOp`` dicts.

The text is the whole graph, so anything in the graph but not in the text is removed. Identity is
the **handle**; a rename keeps the component id when it is declared (``lambda new was old`` or
the request's ``renames`` map) and becomes a ``component.update`` of ``/handle``. A ``was`` that
was already applied (old handle gone, new handle present) is a no-op, so the clause can stay in
the text after the change set lands.

Ops are camelCase dicts in the warehouse vocabulary (``warehouse/domain/change_set/ops.py``); the
domain does not import the warehouse. ``op_spans[i]`` is the source location of ``ops[i]`` so
warehouse validation issues (``/ops/{i}/…``) can be mapped back onto the text.

Fields the DSL does not own (``name``, ``tags``, ``ownership``, ``sourceRefs``, ``extensions``)
are never touched; override keys the printer cannot represent are never unset.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.modules.dsl.domain import diagnostics as codes
from app.modules.dsl.domain.ast import Document, EdgeDecl, NodeDecl, attrs_to_overrides
from app.modules.dsl.domain.diagnostics import DOCUMENT_SPAN, Diagnostic, Span
from app.modules.dsl.domain.graph import GraphComponent, GraphEdge, GraphModel
from app.modules.dsl.domain.printer import representable_key
from app.modules.dsl.domain.semantics import Resolved

MAX_OPS = 500
MAX_TEMP_ID = 64
TEMP_PREFIX = "h:"


@dataclass(slots=True)
class CompileSummary:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    renamed: dict[str, str] = field(default_factory=dict)  # old → new
    reparented: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    edges_added: int = 0
    edges_updated: int = 0
    edges_removed: int = 0


@dataclass(slots=True)
class CompileResult:
    ops: list[dict[str, Any]] = field(default_factory=list)
    op_spans: list[Span] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    summary: CompileSummary = field(default_factory=CompileSummary)


def temp_id(handle: str) -> str:
    """Deterministic temp id for a new component (the warehouse caps temp ids at 64 chars)."""
    if len(handle) <= MAX_TEMP_ID - len(TEMP_PREFIX):
        return f"{TEMP_PREFIX}{handle}"
    return f"{TEMP_PREFIX}{hashlib.sha256(handle.encode()).hexdigest()[:40]}"


def pointer(*segments: str) -> str:
    """RFC 6901 JSON Pointer."""
    return "".join("/" + s.replace("~", "~0").replace("/", "~1") for s in segments)


def canonical(value: Any) -> str:
    """Type-sensitive equality (``True`` ≠ ``1``, ``1`` ≠ ``"1"``)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compile_document(
    document: Document,
    resolved: Resolved,
    graph: GraphModel,
    *,
    renames: Mapping[str, str] | None = None,
) -> CompileResult:
    """Diff ``document`` (already semantically valid) against ``graph``."""
    return _Compiler(document, resolved, graph, dict(renames or {})).run()


class _Compiler:
    def __init__(
        self,
        document: Document,
        resolved: Resolved,
        graph: GraphModel,
        renames: dict[str, str],
    ) -> None:
        self.document = document
        self.resolved = resolved
        self.graph = graph
        self.request_renames = renames
        self.result = CompileResult()
        # handle (in text) → matched graph component
        self.matched: dict[str, GraphComponent] = {}
        # buckets, concatenated in a fixed order at the end
        self.adds: list[tuple[dict[str, Any], Span]] = []
        self.updates: list[tuple[dict[str, Any], Span]] = []
        self.reparents: list[tuple[dict[str, Any], Span]] = []
        self.edge_adds: list[tuple[dict[str, Any], Span]] = []
        self.edge_updates: list[tuple[dict[str, Any], Span]] = []
        self.edge_removes: list[tuple[dict[str, Any], Span]] = []
        self.removes: list[tuple[dict[str, Any], Span]] = []

    def error(self, code: str, message: str, span: Span) -> None:
        self.result.diagnostics.append(Diagnostic(code, message, span))

    # -- matching -------------------------------------------------------------------------------

    def _renames(self) -> dict[str, tuple[str, Span]]:
        """new handle → (old handle, span), validated."""
        out: dict[str, tuple[str, Span]] = {}
        nodes = self.resolved.nodes
        for node in nodes.values():
            if node.was:
                out[node.handle] = (node.was, node.was_span or node.handle_span)
        for old, new in sorted(self.request_renames.items()):
            target = nodes.get(new)
            if target is None:
                self.error(
                    codes.COMPILE_UNKNOWN_RENAME,
                    f"Rename target '{new}' is not declared in the text.",
                    DOCUMENT_SPAN,
                )
                continue
            if new in out and out[new][0] != old:
                self.error(
                    codes.COMPILE_RENAME_CONFLICT,
                    f"'{new}' is renamed from both '{out[new][0]}' and '{old}'.",
                    target.handle_span,
                )
                continue
            out[new] = (old, target.was_span or target.handle_span)
        sources: dict[str, str] = {}
        valid: dict[str, tuple[str, Span]] = {}
        for new, (old, span) in sorted(out.items()):
            if old in sources:
                self.error(
                    codes.COMPILE_RENAME_CONFLICT,
                    f"'{old}' is renamed to both '{sources[old]}' and '{new}'.",
                    span,
                )
                continue
            sources[old] = new
            in_graph_old = old in self.graph.by_handle
            in_graph_new = new in self.graph.by_handle
            if in_graph_old and in_graph_new:
                self.error(
                    codes.COMPILE_RENAME_CONFLICT,
                    f"Cannot rename '{old}' to '{new}': both exist. Remove one first.",
                    span,
                )
                continue
            if in_graph_old and old in self.resolved.nodes:
                self.error(
                    codes.COMPILE_RENAME_CONFLICT,
                    f"'{old}' is renamed to '{new}' but is still declared in the text.",
                    span,
                )
                continue
            if not in_graph_old and not in_graph_new:
                self.error(
                    codes.COMPILE_UNKNOWN_RENAME,
                    f"No component named '{old}' to rename.",
                    span,
                )
                continue
            valid[new] = (old, span)  # already-applied renames (only `new` exists) are no-ops
        return valid

    def _match(self) -> None:
        renames = self._renames()
        for handle in self.resolved.nodes:
            component = self.graph.by_handle.get(handle)
            if component is None and handle in renames:
                component = self.graph.by_handle.get(renames[handle][0])
            if component is not None:
                self.matched[handle] = component

    def ref(self, handle: str | None) -> str | None:
        if handle is None:
            return None
        component = self.matched.get(handle)
        return component.id if component else temp_id(handle)

    # -- run ------------------------------------------------------------------------------------

    def run(self) -> CompileResult:
        self._match()
        if self.result.diagnostics:
            return self.result
        for node in self.document.walk():
            if self.resolved.nodes.get(node.handle) is not node:
                continue
            component = self.matched.get(node.handle)
            if component is None:
                self._add(node)
            else:
                self._update(node, component)
        matched_ids = {c.id for c in self.matched.values()}
        removed_ids: set[str] = set()
        for component in sorted(self.graph.components.values(), key=lambda c: c.handle):
            if component.id not in matched_ids:
                removed_ids.add(component.id)
                self.removes.append(({"op": "component.remove", "targetId": component.id}, DOCUMENT_SPAN))
                self.result.summary.removed.append(component.handle)
        self._edges(removed_ids)
        if self.result.diagnostics:
            return self.result
        for bucket in (
            self.adds,
            self.updates,
            self.reparents,
            self.edge_adds,
            self.edge_updates,
            self.edge_removes,
            self.removes,
        ):
            for op, span in bucket:
                self.result.ops.append(op)
                self.result.op_spans.append(span)
        if len(self.result.ops) > MAX_OPS:
            self.error(
                codes.COMPILE_TOO_MANY_OPS,
                f"This edit produces {len(self.result.ops)} operations; the limit per change set "
                f"is {MAX_OPS}. Apply it in smaller steps.",
                DOCUMENT_SPAN,
            )
        return self.result

    # -- components -----------------------------------------------------------------------------

    def _add(self, node: NodeDecl) -> None:
        draft: dict[str, Any] = {
            "tempId": temp_id(node.handle),
            "handle": node.handle,
            "kind": self.resolved.kinds[node.handle],
            "overrides": attrs_to_overrides(node.attrs),
        }
        if node.parent is not None:
            draft["parentId"] = self.ref(node.parent)
        if node.owner is not None:
            draft["ownedById"] = self.ref(node.owner)
        self.adds.append(({"op": "component.add", "component": draft}, node.span))
        self.result.summary.added.append(node.handle)

    def _update(self, node: NodeDecl, component: GraphComponent) -> None:
        kind = self.resolved.kinds[node.handle]
        if kind != component.kind:
            self.error(
                codes.COMPILE_KIND_CHANGE,
                f"'{node.handle}' is a {component.kind}; changing its kind to {kind} is not an "
                "edit. Remove it and declare a new component with a different handle.",
                node.kind_span,
            )
            return
        desired_owner = self.ref(node.owner)
        if desired_owner != component.owned_by_id:
            self.error(
                codes.COMPILE_OWNER_CHANGE,
                f"The owner of '{node.handle}' cannot be changed by an edit"
                + (
                    f" (it belongs to '{self.graph.handle_of(component.owned_by_id)}')."
                    if component.owned_by_id
                    else " (it has no owner)."
                ),
                node.owner_span or node.handle_span,
            )
            return
        changed = False
        if node.handle != component.handle:
            self.updates.append(
                (
                    {
                        "op": "component.update",
                        "targetId": component.id,
                        "path": "/handle",
                        "value": node.handle,
                    },
                    node.was_span or node.handle_span,
                )
            )
            self.result.summary.renamed[component.handle] = node.handle
        desired = attrs_to_overrides(node.attrs)
        current = component.overrides
        spans = {attr.path[0]: attr.span for attr in node.attrs}
        for key in sorted(set(desired) | set(current)):
            if not representable_key(key):
                continue
            path = pointer("overrides", key)
            if key not in desired:
                self.updates.append(
                    (
                        {
                            "op": "component.update",
                            "targetId": component.id,
                            "path": path,
                            "unset": True,
                        },
                        node.span,
                    )
                )
                changed = True
            elif key not in current or canonical(desired[key]) != canonical(current[key]):
                self.updates.append(
                    (
                        {
                            "op": "component.update",
                            "targetId": component.id,
                            "path": path,
                            "value": desired[key],
                        },
                        spans.get(key, node.span),
                    )
                )
                changed = True
        if changed:
            self.result.summary.updated.append(node.handle)
        desired_parent = self.ref(node.parent)
        current_parent = component.parent_id if component.parent_id in self.graph.components else None
        if desired_parent != current_parent:
            self.reparents.append(
                (
                    {
                        "op": "component.reparent",
                        "targetId": component.id,
                        "parentId": desired_parent,
                    },
                    node.span,
                )
            )
            self.result.summary.reparented.append(node.handle)

    # -- edges ----------------------------------------------------------------------------------

    def _edges(self, removed_ids: set[str]) -> None:
        current = {(edge.from_id, edge.to_id, edge.intent): edge for edge in self.graph.edges.values()}
        seen: set[tuple[str, str, str]] = set()
        for position, decl in enumerate(self.document.edges):
            intent = self.resolved.intents.get(position)
            if intent is None:
                continue
            source, target = self.ref(decl.source), self.ref(decl.target)
            if source is None or target is None:
                continue
            key = (source, target, intent)
            seen.add(key)
            existing = current.get(key)
            if existing is None:
                self._edge_add(decl, source, target, intent)
                continue
            fields = _edge_fields(decl)
            stored = {
                "actions": list(existing.actions),
                "protocol": existing.protocol,
                "port": existing.port,
                "config": existing.config,
            }
            touched = False
            for name in ("actions", "protocol", "port", "config"):
                if canonical(fields[name]) != canonical(stored[name]):
                    self.edge_updates.append(
                        (
                            {
                                "op": "edge.update",
                                "targetId": existing.id,
                                "path": f"/{name}",
                                "value": fields[name],
                            },
                            decl.actions_span if name == "actions" and decl.actions_span else decl.span,
                        )
                    )
                    touched = True
            if touched:
                self.result.summary.edges_updated += 1
        for key, edge in sorted(current.items(), key=lambda item: item[1].id):
            if key in seen:
                continue
            if edge.from_id in removed_ids or edge.to_id in removed_ids:
                continue  # removing a component removes its edges
            self.edge_removes.append(({"op": "edge.remove", "targetId": edge.id}, DOCUMENT_SPAN))
            self.result.summary.edges_removed += 1

    def _edge_add(self, decl: EdgeDecl, source: str, target: str, intent: str) -> None:
        fields = _edge_fields(decl)
        draft: dict[str, Any] = {"fromId": source, "toId": target, "intent": intent}
        if fields["actions"]:
            draft["actions"] = fields["actions"]
        if fields["protocol"] is not None:
            draft["protocol"] = fields["protocol"]
        if fields["port"] is not None:
            draft["port"] = fields["port"]
        if fields["config"]:
            draft["config"] = fields["config"]
        self.edge_adds.append(({"op": "edge.add", "edge": draft}, decl.span))
        self.result.summary.edges_added += 1


def _edge_fields(decl: EdgeDecl) -> dict[str, Any]:
    return {
        "actions": list(decl.actions),
        "protocol": decl.protocol,
        "port": decl.port,
        "config": attrs_to_overrides(decl.attrs),
    }


def document_graph(document: Document, resolved: Resolved) -> GraphModel:
    """The graph a document describes, with handles as ids (for ``format`` and round-trip tests).

    Unknown kinds keep the token as written; edges that failed semantic checks are dropped.
    """
    components = [
        GraphComponent(
            id=node.handle,
            handle=node.handle,
            kind=resolved.kinds.get(node.handle, node.kind),
            parent_id=node.parent,
            owned_by_id=node.owner,
            overrides=attrs_to_overrides(node.attrs),
        )
        for node in resolved.nodes.values()
    ]
    edges = [
        GraphEdge(
            id=f"{decl.source}->{decl.target}:{resolved.intents[position]}",
            from_id=decl.source,
            to_id=decl.target,
            intent=resolved.intents[position],
            protocol=decl.protocol,
            port=decl.port,
            actions=decl.actions,
            config=attrs_to_overrides(decl.attrs),
        )
        for position, decl in enumerate(document.edges)
        if position in resolved.intents
    ]
    return GraphModel(components, edges)

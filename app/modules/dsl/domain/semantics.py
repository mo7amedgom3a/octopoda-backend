"""Catalog-level checks on a parsed document.

These mirror the warehouse's structural rules (allowed parents, edge rules, duplicate edges) so an
editor gets errors on the exact token while typing. The warehouse stays the authority: compile
also runs ``validate`` and maps its issues back onto the text.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.modules.dsl.domain import diagnostics as codes
from app.modules.dsl.domain.ast import Attr, Document, NodeDecl
from app.modules.dsl.domain.diagnostics import Diagnostic
from app.modules.dsl.domain.kinds import INTENT_ALIASES, DslKind, KindIndex, resolve_intent, suggest
from app.shared.vocabulary import Intent


@dataclass(slots=True)
class Resolved:
    """Facts semantics establishes for the compiler."""

    #: handle → type key, for every declared node with a known kind.
    kinds: dict[str, str] = field(default_factory=dict)
    #: First declaration per handle (duplicates are diagnosed and dropped).
    nodes: dict[str, NodeDecl] = field(default_factory=dict)
    #: edge index → resolved intent value (only for edges that passed every check).
    intents: dict[int, str] = field(default_factory=dict)


def check(
    document: Document,
    index: KindIndex,
    *,
    architecture_name: str | None = None,
) -> tuple[Resolved, list[Diagnostic]]:
    """Check ``document`` against the catalog (the text is the whole graph)."""
    diagnostics: list[Diagnostic] = []
    resolved = Resolved()

    if architecture_name and document.header is not None and document.header.name != architecture_name:
        diagnostics.append(
            Diagnostic(
                codes.SEM_HEADER_MISMATCH,
                f"This text names architecture '{document.header.name}', but it is being "
                f"applied to '{architecture_name}'.",
                document.header.name_span,
                severity="warning",
            )
        )

    for node in document.walk():
        _check_node(node, index, resolved, diagnostics)

    for node in resolved.nodes.values():
        _check_parent(node, index, resolved, diagnostics)
        _check_owner(node, index, resolved, diagnostics)

    _check_edges(document, index, resolved, diagnostics)
    return resolved, diagnostics


def _check_edges(
    document: Document,
    index: KindIndex,
    resolved: Resolved,
    diagnostics: list[Diagnostic],
) -> None:
    seen_edges: set[tuple[str, str, str]] = set()
    for position, edge in enumerate(document.edges):
        endpoint_kinds: list[str] = []
        for handle, span in ((edge.source, edge.source_span), (edge.target, edge.target_span)):
            type_key = resolved.kinds.get(handle)
            if type_key is None:
                if handle not in resolved.nodes:  # unknown kind is already diagnosed
                    diagnostics.append(
                        Diagnostic(
                            codes.SEM_UNKNOWN_HANDLE,
                            f"No component named '{handle}'.",
                            span,
                            fix=_did_you_mean(handle, resolved.nodes),
                        )
                    )
            else:
                endpoint_kinds.append(type_key)
        intent = resolve_intent(edge.intent)
        if intent is None:
            diagnostics.append(
                Diagnostic(
                    codes.SEM_INVALID_INTENT,
                    f"Unknown intent '{edge.intent}'.",
                    edge.intent_span,
                    fix=_did_you_mean(edge.intent, _all_intents()),
                )
            )
        if len(endpoint_kinds) != 2 or intent is None:  # noqa: PLR2004
            continue
        if edge.source == edge.target:
            diagnostics.append(
                Diagnostic(
                    codes.SEM_INVALID_EDGE,
                    "A component cannot be connected to itself.",
                    edge.span,
                )
            )
            continue
        source_kind, target_kind = endpoint_kinds
        rule = index.rule(source_kind, target_kind)
        if rule is None:
            source = index.get(source_kind)
            targets = sorted({r.target for r in source.outbound}) if source else []
            diagnostics.append(
                Diagnostic(
                    codes.SEM_INVALID_EDGE,
                    f"{index.alias_for(source_kind)} cannot connect to "
                    f"{index.alias_for(target_kind)}"
                    + (
                        f"; it can connect to: {', '.join(index.alias_for(t) for t in targets)}"
                        if targets
                        else ""
                    )
                    + ".",
                    edge.source_span.to(edge.target_span),
                )
            )
            continue
        if intent.value not in rule.intents:
            diagnostics.append(
                Diagnostic(
                    codes.SEM_INVALID_INTENT,
                    f"Intent '{intent.value}' is not allowed from {index.alias_for(source_kind)} "
                    f"to {index.alias_for(target_kind)}; allowed: "
                    f"{', '.join(sorted(rule.intents))}.",
                    edge.intent_span,
                    fix={"choices": sorted(rule.intents)},
                )
            )
            continue
        bad_actions = [action for action in edge.actions if action not in rule.actions]
        if bad_actions:
            diagnostics.append(
                Diagnostic(
                    codes.SEM_INVALID_ACTION,
                    f"Action(s) {', '.join(bad_actions)} are not allowed on this edge"
                    + (f"; allowed: {', '.join(sorted(rule.actions))}" if rule.actions else "")
                    + ".",
                    edge.actions_span or edge.span,
                    fix={"choices": sorted(rule.actions)} if rule.actions else None,
                )
            )
            continue
        key = (edge.source, edge.target, intent.value)
        if key in seen_edges:
            diagnostics.append(
                Diagnostic(
                    codes.SEM_DUPLICATE_EDGE,
                    f"Duplicate '{intent.value}' edge from {edge.source} to {edge.target}.",
                    edge.span,
                )
            )
            continue
        seen_edges.add(key)
        resolved.intents[position] = intent.value


def _check_node(
    node: NodeDecl,
    index: KindIndex,
    resolved: Resolved,
    diagnostics: list[Diagnostic],
) -> None:
    if node.handle in resolved.nodes:
        diagnostics.append(
            Diagnostic(
                codes.SEM_DUPLICATE_HANDLE,
                f"Handle '{node.handle}' is already used.",
                node.handle_span,
            )
        )
        return
    kind = index.resolve(node.kind)
    resolved.nodes[node.handle] = node
    if kind is None:
        diagnostics.append(
            Diagnostic(
                codes.SEM_UNKNOWN_KIND,
                f"Unknown kind '{node.kind}'.",
                node.kind_span,
                fix=_did_you_mean(node.kind, index.tokens()),
            )
        )
        return
    resolved.kinds[node.handle] = kind.type_key
    for attr in node.attrs:
        _check_attr(attr, kind, diagnostics)


def _check_parent(
    node: NodeDecl,
    index: KindIndex,
    resolved: Resolved,
    diagnostics: list[Diagnostic],
) -> None:
    if node.parent is None:
        return
    type_key = resolved.kinds.get(node.handle)
    parent_key = resolved.kinds.get(node.parent)
    if type_key is None or parent_key is None:
        return
    kind = index.get(type_key)
    if kind is None:
        return
    if not kind.allowed_parents:
        diagnostics.append(
            Diagnostic(
                codes.SEM_INVALID_PARENT,
                f"{kind.alias} is a top-level kind and cannot be nested inside "
                f"{index.alias_for(parent_key)}.",
                node.kind_span,
            )
        )
    elif parent_key not in kind.allowed_parents:
        allowed = ", ".join(sorted(index.alias_for(p) for p in kind.allowed_parents))
        diagnostics.append(
            Diagnostic(
                codes.SEM_INVALID_PARENT,
                f"{kind.alias} cannot be placed inside {index.alias_for(parent_key)}; "
                f"allowed parents: {allowed}.",
                node.kind_span,
            )
        )


def _check_owner(
    node: NodeDecl,
    index: KindIndex,
    resolved: Resolved,
    diagnostics: list[Diagnostic],
) -> None:
    if node.owner is None or node.owner_span is None:
        return
    if node.owner == node.handle:
        diagnostics.append(
            Diagnostic(codes.SEM_INVALID_OWNER, "A component cannot own itself.", node.owner_span)
        )
        return
    if node.owner not in resolved.nodes:
        diagnostics.append(
            Diagnostic(
                codes.SEM_UNKNOWN_OWNER,
                f"No component named '{node.owner}' to own '{node.handle}'.",
                node.owner_span,
                fix=_did_you_mean(node.owner, resolved.nodes),
            )
        )
        return
    type_key = resolved.kinds.get(node.handle)
    owner_key = resolved.kinds.get(node.owner)
    owner_kind = index.get(owner_key) if owner_key else None
    if type_key is None or owner_kind is None:
        return
    if type_key not in owner_kind.companions:
        allowed = ", ".join(sorted(index.alias_for(c) for c in owner_kind.companions)) or "none"
        diagnostics.append(
            Diagnostic(
                codes.SEM_INVALID_OWNER,
                f"{index.alias_for(type_key)} is not a companion of {owner_kind.alias}; "
                f"its companions are: {allowed}.",
                node.owner_span,
            )
        )


_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
    "null": (type(None),),
}


def value_matches(schema: Mapping[str, Any], value: Any) -> bool:
    """Shallow JSON-type check of ``value`` against a property schema (deep checks: warehouse)."""
    declared = schema.get("type")
    if declared is None:
        return True
    types = declared if isinstance(declared, list) else [declared]
    for name in types:
        python_types = _JSON_TYPES.get(str(name))
        if python_types is None:
            return True
        if isinstance(value, bool) and name in ("integer", "number"):
            continue
        if isinstance(value, python_types):
            return True
    return False


def _check_attr(attr: Attr, kind: DslKind, diagnostics: list[Diagnostic]) -> None:
    top = attr.path[0]
    if not kind.closed:
        return
    schema = kind.properties.get(top)
    if schema is None:
        diagnostics.append(
            Diagnostic(
                codes.SEM_UNKNOWN_KEY,
                f"{kind.alias} has no attribute '{top}'.",
                attr.key_span,
                fix=_did_you_mean(top, kind.properties),
            )
        )
        return
    if len(attr.path) > 1:
        # Dotted path: walk nested object schemas where they are declared.
        node: Mapping[str, Any] = schema
        for depth, segment in enumerate(attr.path[1:], start=1):
            if node.get("type") != "object":
                diagnostics.append(
                    Diagnostic(
                        codes.SEM_TYPE,
                        f"'{'.'.join(attr.path[:depth])}' is not an object; set it as a whole "
                        "value instead of a dotted key.",
                        attr.key_span,
                    )
                )
                return
            props = node.get("properties")
            if isinstance(props, Mapping):
                child = props.get(segment)
                if child is None:
                    diagnostics.append(
                        Diagnostic(
                            codes.SEM_UNKNOWN_KEY,
                            f"'{'.'.join(attr.path[:depth])}' has no field '{segment}'.",
                            attr.key_span,
                            fix=_did_you_mean(segment, props),
                        )
                    )
                    return
                node = child
            else:
                extra = node.get("additionalProperties")
                node = extra if isinstance(extra, Mapping) else {}
        schema = node
    if not value_matches(schema, attr.value):
        expected = schema.get("type")
        diagnostics.append(
            Diagnostic(
                codes.SEM_TYPE,
                f"'{attr.key}' expects {expected}, got {_json_type(attr.value)}.",
                attr.value_span,
            )
        )
        return
    enum = kind.enums.get(attr.key)
    if enum and attr.value not in enum:
        diagnostics.append(
            Diagnostic(
                codes.SEM_TYPE,
                f"'{attr.value}' is not a known value for '{attr.key}'; known: "
                f"{', '.join(str(v) for v in enum)}.",
                attr.value_span,
                severity="warning",
                fix={"choices": list(enum)},
            )
        )


def _json_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    names = {int: "integer", float: "number", str: "string", list: "array", dict: "object"}
    return next((name for kind, name in names.items() if isinstance(value, kind)), "null")


def _all_intents() -> list[str]:
    return [i.value for i in Intent] + list(INTENT_ALIASES)


def _did_you_mean(word: str, candidates: Any) -> dict[str, Any] | None:
    matches = suggest(word, candidates)
    return {"didYouMean": matches} if matches else None

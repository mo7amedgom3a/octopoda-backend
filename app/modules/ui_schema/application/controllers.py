"""Canvas actions → warehouse change-set ops (pure; no I/O).

The canvas speaks in user gestures — *add a node here, connect these two, move this into that
subnet* — and this module translates them into the one write vocabulary the warehouse accepts. It
never writes anything itself. Positions are not semantic: ``position`` (and ``add.position``)
become layout placements that the service merges into the shared layout after a successful apply.

Ids in actions are component/edge UUID strings (the API decodes ``cmp_``/``edg_``) or client
**refs**: a short string naming something added earlier in the same batch (``"n1"``), so one
request can add a subnet and place a function inside it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from app.modules.ui_schema.ports.outbound import GraphSnapshot, KindView, Placement

TEMP_PREFIX = "ui-"
_HANDLE_RE = re.compile(r"[^a-z0-9]+")

UNKNOWN_COMPONENT = "OCTO_UI_400_UNKNOWN_COMPONENT"
UNKNOWN_CONNECTION = "OCTO_UI_400_UNKNOWN_CONNECTION"
UNKNOWN_KIND = "OCTO_UI_400_UNKNOWN_KIND"
INVALID_EDGE = "OCTO_UI_400_INVALID_EDGE"
INTENT_REQUIRED = "OCTO_UI_400_INTENT_REQUIRED"
EMPTY_ACTION = "OCTO_UI_400_EMPTY_ACTION"
DUPLICATE_REF = "OCTO_UI_400_DUPLICATE_REF"


# --- actions (parsed by the API) -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AddAction:
    kind: str
    ref: str | None = None
    handle: str | None = None
    name: str | None = None
    parent: str | None = None
    config: dict[str, Any] = field(default_factory=dict)
    position: Placement | None = None


@dataclass(frozen=True, slots=True)
class UpdateAction:
    component: str
    config: dict[str, Any] = field(default_factory=dict)  # a None value unsets the key
    name: str | None = None
    handle: str | None = None


@dataclass(frozen=True, slots=True)
class MoveAction:
    component: str
    parent: str | None


@dataclass(frozen=True, slots=True)
class PositionAction:
    component: str
    placement: Placement


@dataclass(frozen=True, slots=True)
class ConnectAction:
    source: str
    target: str
    ref: str | None = None
    intent: str | None = None
    actions: tuple[str, ...] = ()
    protocol: str | None = None
    port: int | None = None


@dataclass(frozen=True, slots=True)
class DisconnectAction:
    connection: str


@dataclass(frozen=True, slots=True)
class RemoveAction:
    component: str
    with_children: bool = False


Action = (
    AddAction | UpdateAction | MoveAction | PositionAction | ConnectAction | DisconnectAction | RemoveAction
)


# --- result -------------------------------------------------------------------------------------


@dataclass(slots=True)
class Translation:
    ops: list[dict[str, Any]] = field(default_factory=list)
    #: ``op_actions[i]`` = index of the action that produced ``ops[i]`` (to map warehouse issues).
    op_actions: list[int] = field(default_factory=list)
    #: (component id or temp id, placement, action index)
    placements: list[tuple[str, Placement, int]] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)
    #: client ref → temp id
    refs: dict[str, str] = field(default_factory=dict)

    def issue(self, index: int, code: str, message: str, **extra: Any) -> None:
        self.issues.append({"code": code, "message": message, "actionIndex": index, **extra})

    def emit(self, index: int, op: dict[str, Any]) -> None:
        self.ops.append(op)
        self.op_actions.append(index)


def temp_id(ref: str) -> str:
    return f"{TEMP_PREFIX}{ref}"


def translate(actions: list[Action], graph: GraphSnapshot, kinds: dict[str, KindView]) -> Translation:
    return _Translator(graph, kinds).run(actions)


class _Translator:
    def __init__(self, graph: GraphSnapshot, kinds: dict[str, KindView]) -> None:
        self.kinds = kinds
        self.out = Translation()
        self.live = {
            str(node_id): node for node_id, node in graph.nodes.items() if node.lifecycle != "deleted"
        }
        self.edges = {str(edge_id): edge for edge_id, edge in graph.edges.items()}
        self.added_kinds: dict[str, str] = {}  # temp id → kind
        self.handles = {node.handle for node in self.live.values()}

    def run(self, actions: list[Action]) -> Translation:
        self._register_refs(actions)
        handlers = {
            AddAction: self._add,
            UpdateAction: self._update,
            MoveAction: self._move,
            PositionAction: self._position,
            ConnectAction: self._connect,
            DisconnectAction: self._disconnect,
            RemoveAction: self._remove,
        }
        for index, action in enumerate(actions):
            handlers[type(action)](index, action)  # type: ignore[operator]
        return self.out

    # -- refs and lookups -------------------------------------------------------------------------

    def _register_refs(self, actions: list[Action]) -> None:
        """Pass 1: refs are known before any action runs, so order inside a batch is free."""
        for index, action in enumerate(actions):
            ref = action.ref if isinstance(action, (AddAction, ConnectAction)) else None
            if ref is None:
                continue
            if ref in self.out.refs or ref in self.live:
                self.out.issue(index, DUPLICATE_REF, f"ref {ref!r} is used twice in this batch")
                continue
            self.out.refs[ref] = temp_id(ref)
            if isinstance(action, AddAction):
                self.added_kinds[temp_id(ref)] = action.kind

    def _component(self, index: int, value: str | None, field_name: str) -> str | None:
        if value is None:
            return None
        if value in self.live:
            return value
        if value in self.out.refs and self.out.refs[value] in self.added_kinds:
            return self.out.refs[value]
        self.out.issue(
            index, UNKNOWN_COMPONENT, f"No component {value!r} in this architecture", field=field_name
        )
        return None

    def _existing(self, index: int, value: str, verb: str) -> str | None:
        target = self._component(index, value, "componentId")
        if target is not None and target not in self.live:
            self.out.issue(
                index, UNKNOWN_COMPONENT, f"{verb} a component after it is added, not in the same batch"
            )
            return None
        return target

    def _kind_of(self, reference: str) -> str | None:
        node = self.live.get(reference)
        return node.kind if node is not None else self.added_kinds.get(reference)

    # -- handlers ---------------------------------------------------------------------------------

    def _add(self, index: int, action: AddAction) -> None:
        if action.kind not in self.kinds:
            self.out.issue(index, UNKNOWN_KIND, f"Unknown kind {action.kind!r}", field="kind")
            return
        handle = action.handle or _new_handle(action.kind, self.handles)
        self.handles.add(handle)
        ref = action.ref or f"a{index}"
        if action.ref is None:
            self.out.refs[ref] = temp_id(ref)
            self.added_kinds[temp_id(ref)] = action.kind
        draft: dict[str, Any] = {
            "tempId": self.out.refs[ref],
            "handle": handle,
            "kind": action.kind,
            "overrides": {k: v for k, v in action.config.items() if v is not None},
        }
        if action.name:
            draft["name"] = action.name
        if action.parent is not None:
            parent = self._component(index, action.parent, "parentId")
            if parent is None:
                return
            draft["parentId"] = parent
        self.out.emit(index, {"op": "component.add", "component": draft})
        if action.position is not None:
            self.out.placements.append((self.out.refs[ref], action.position, index))

    def _update(self, index: int, action: UpdateAction) -> None:
        target = self._existing(index, action.component, "Update")
        if target is None:
            return
        before = len(self.out.ops)
        for key, value in sorted(action.config.items()):
            path = "/overrides/" + key.replace("~", "~0").replace("/", "~1")
            op: dict[str, Any] = {"op": "component.update", "targetId": target, "path": path}
            op.update({"unset": True} if value is None else {"value": value})
            self.out.emit(index, op)
        if action.name is not None:
            self.out.emit(
                index, {"op": "component.update", "targetId": target, "path": "/name", "value": action.name}
            )
        if action.handle is not None and action.handle != self.live[target].handle:
            self.out.emit(
                index,
                {"op": "component.update", "targetId": target, "path": "/handle", "value": action.handle},
            )
        if len(self.out.ops) == before:
            self.out.issue(index, EMPTY_ACTION, "Nothing to update")

    def _move(self, index: int, action: MoveAction) -> None:
        target = self._component(index, action.component, "componentId")
        parent = self._component(index, action.parent, "parentId") if action.parent is not None else None
        if target is None or (action.parent is not None and parent is None):
            return
        self.out.emit(index, {"op": "component.reparent", "targetId": target, "parentId": parent})

    def _position(self, index: int, action: PositionAction) -> None:
        target = self._component(index, action.component, "componentId")
        if target is not None:
            self.out.placements.append((target, action.placement, index))

    def _connect(self, index: int, action: ConnectAction) -> None:
        source = self._component(index, action.source, "fromId")
        target = self._component(index, action.target, "toId")
        if source is None or target is None:
            return
        source_kind, target_kind = self._kind_of(source), self._kind_of(target)
        kind = self.kinds.get(source_kind or "")
        rule = kind.connections.get(target_kind or "") if kind is not None else None
        if not rule:
            allowed = sorted(kind.connections) if kind is not None else []
            self.out.issue(
                index,
                INVALID_EDGE,
                f"{source_kind} cannot connect to {target_kind}",
                fix={"targets": allowed},
            )
            return
        intent = action.intent
        if intent is None:
            if len(rule) != 1:
                self.out.issue(
                    index, INTENT_REQUIRED, "Choose the connection intent", fix={"choices": list(rule)}
                )
                return
            intent = rule[0]
        edge: dict[str, Any] = {"fromId": source, "toId": target, "intent": intent}
        if action.ref:
            edge["tempId"] = self.out.refs[action.ref]
        if action.actions:
            edge["actions"] = list(action.actions)
        if action.protocol:
            edge["protocol"] = action.protocol
        if action.port is not None:
            edge["port"] = action.port
        self.out.emit(index, {"op": "edge.add", "edge": edge})

    def _disconnect(self, index: int, action: DisconnectAction) -> None:
        if action.connection not in self.edges:
            self.out.issue(
                index, UNKNOWN_CONNECTION, f"No connection {action.connection!r}", field="connectionId"
            )
            return
        self.out.emit(index, {"op": "edge.remove", "targetId": action.connection})

    def _remove(self, index: int, action: RemoveAction) -> None:
        target = self._existing(index, action.component, "Remove")
        if target is None:
            return
        for item in [target, *(_descendants(target, self.live) if action.with_children else [])]:
            self.out.emit(index, {"op": "component.remove", "targetId": item})


def _descendants(root: str, live: dict[str, Any]) -> list[str]:
    children: dict[str, list[str]] = {}
    for node_id, node in live.items():
        if node.parent_id is not None:
            children.setdefault(str(node.parent_id), []).append(node_id)
    found: list[str] = []
    stack = list(children.get(root, []))
    while stack:
        node_id = stack.pop()
        found.append(node_id)
        stack.extend(children.get(node_id, []))
    return sorted(found)


def _new_handle(kind: str, taken: set[str]) -> str:
    base = _HANDLE_RE.sub(
        "-", kind.lower().removeprefix("aws_").removeprefix("gcp_").removeprefix("azure_")
    ).strip("-")
    base = (base or "component")[:100]
    number = 1
    while f"{base}-{number}" in taken:
        number += 1
    return f"{base}-{number}"


def is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


__all__ = [
    "Action",
    "AddAction",
    "ConnectAction",
    "DisconnectAction",
    "MoveAction",
    "PositionAction",
    "RemoveAction",
    "Translation",
    "UpdateAction",
    "temp_id",
    "translate",
]

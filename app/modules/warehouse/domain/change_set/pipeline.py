"""Plan builder: turn typed ops into the next graph state, purely.

No I/O, no catalog, no database. The input is the head graph; the output is the final state of
every subject the change set touches, the temp-id map, the JSON-Pointer paths that were written
(for provenance and conflict checks) and the resolved ops that go into the change log.

Op order is fixed and independent of the request order: adds → updates → reparents → edge adds →
edge removes → component removes. That makes ``tempId`` references resolve in any order and lets a
remove cascade over the final edge set.
"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from app.modules.warehouse.domain.change_set.codes import ERROR_INVALID_EDGE
from app.modules.warehouse.domain.change_set.ops import (
    ChangeOp,
    ComponentAdd,
    ComponentRemove,
    ComponentReparent,
    ComponentRetype,
    ComponentUpdate,
    EdgeAdd,
    EdgeRemove,
    EdgeUpdate,
)
from app.modules.warehouse.domain.entities import Component, Connection
from app.modules.warehouse.domain.exceptions import PlanError
from app.modules.warehouse.domain.repositories import LiveGraph
from app.modules.warehouse.domain.value_objects import GraphSubject, Lifecycle
from app.shared.clock import utcnow
from app.shared.ids import new_id

#: Fields ``component.update`` may address, keyed by the camelCase root the API uses.
_COMPONENT_UPDATE_ROOTS: dict[str, str] = {
    "name": "name",
    "handle": "handle",
    "tags": "tags",
    "overrides": "overrides",
    "ownership": "ownership",
    "sourceRefs": "source_refs",
    "extensions": "extensions",
    "lifecycle": "lifecycle",
}

#: Fields ``edge.update`` may address.
_EDGE_UPDATE_ROOTS: dict[str, str] = {
    "intent": "intent",
    "protocol": "protocol",
    "port": "port",
    "actions": "actions",
    "config": "config",
}

_MISSING = object()


@dataclass(frozen=True, slots=True)
class TouchedPath:
    """One provenance row's worth of information: which subject, which path, which op."""

    subject: GraphSubject
    subject_id: UUID
    path: str
    op_index: int


@dataclass(slots=True)
class Plan:
    """Everything an apply needs, and nothing the database has to decide."""

    revision: int
    components: dict[UUID, Component]
    connections: dict[UUID, Connection]
    removed_component_ids: list[UUID]
    removed_connection_ids: list[UUID]
    id_map: dict[str, tuple[GraphSubject, UUID]]
    resolved_ops: list[ChangeOp]
    touched_paths: list[TouchedPath]
    changed_component_ids: list[UUID] = field(default_factory=list)
    changed_connection_ids: list[UUID] = field(default_factory=list)

    def origin_index(self, subject: GraphSubject, subject_id: UUID) -> int:
        for touched in self.touched_paths:
            if touched.subject == subject and touched.subject_id == subject_id:
                return touched.op_index
        return 0


# --- content addressing -----------------------------------------------------------------------


def content_document(component: Component) -> dict[str, Any]:
    """The semantic document hashed for content addressing (WH7): no revision, no timestamps."""
    return {
        "handle": component.handle,
        "name": component.name,
        "kind": component.resource_type_key,
        "canonicalKind": component.canonical_kind_id,
        "parentId": _as_str(component.parent_id),
        "ownedById": _as_str(component.owned_by_id),
        "overrides": component.overrides,
        "tags": component.tags,
        "ownership": component.ownership.model_dump(by_alias=True, mode="json")
        if component.ownership is not None
        else None,
        "sourceRefs": [ref.model_dump(by_alias=True, mode="json") for ref in component.source_refs],
        "extensions": component.extensions,
        "lifecycle": component.lifecycle.value,
    }


def connection_document(connection: Connection) -> dict[str, Any]:
    return {
        "fromId": str(connection.from_component_id),
        "toId": str(connection.to_component_id),
        "intent": connection.intent.value,
        "protocol": connection.protocol,
        "port": connection.port,
        "actions": list(connection.actions),
        "config": connection.config,
        "lifecycle": connection.lifecycle.value,
    }


def content_hash(document: Mapping[str, Any]) -> bytes:
    blob = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode()).digest()


def semantic_hash(component: Component) -> bytes:
    return content_hash(content_document(component))


def graph_hash(components: Mapping[UUID, Component], connections: Mapping[UUID, Connection]) -> str:
    """Fingerprint of the head: sorted ``(id, current_revision_id)`` pairs of live subjects."""
    parts = [
        f"c:{subject_id}:{component.current_revision_id}"
        for subject_id, component in components.items()
        if component.lifecycle != Lifecycle.DELETED
    ]
    parts.extend(
        f"e:{subject_id}:{connection.current_revision_id}"
        for subject_id, connection in connections.items()
        if connection.lifecycle != Lifecycle.DELETED
    )
    return hashlib.sha256("\n".join(sorted(parts)).encode()).hexdigest()


# --- planner ----------------------------------------------------------------------------------


def build_plan(  # noqa: PLR0912 - a six-pass pipeline is branchy by construction
    ops: list[ChangeOp],
    live: LiveGraph,
    *,
    revision: int,
    org_id: UUID,
    architecture_id: UUID,
) -> Plan:
    """Apply ``ops`` to a working copy of ``live`` and return the plan for ``revision``."""
    components: dict[UUID, Component] = dict(live.components)
    connections: dict[UUID, Connection] = dict(live.connections)
    component_temp: dict[str, UUID] = {}
    connection_temp: dict[str, UUID] = {}
    allocated_components: dict[int, UUID] = {}
    allocated_connections: dict[int, UUID] = {}
    touched: list[TouchedPath] = []
    dirty_components: set[UUID] = set()
    dirty_connections: set[UUID] = set()

    indexed = list(enumerate(ops))
    _allocate_ids(
        indexed,
        component_temp=component_temp,
        connection_temp=connection_temp,
        allocated_components=allocated_components,
        allocated_connections=allocated_connections,
    )

    for index, op in indexed:
        if isinstance(op, ComponentAdd):
            _add_component(
                index,
                op,
                component_id=allocated_components[index],
                components=components,
                temp=component_temp,
                revision=revision,
                org_id=org_id,
                architecture_id=architecture_id,
                touched=touched,
            )
            dirty_components.add(allocated_components[index])

    for index, op in indexed:
        if isinstance(op, ComponentUpdate):
            _update_component(index, op, components, touched)
            dirty_components.add(op.target_id)
        elif isinstance(op, EdgeUpdate):
            _update_connection(index, op, connections, touched)
            dirty_connections.add(op.target_id)

    for index, op in indexed:
        if isinstance(op, ComponentReparent):
            _reparent(index, op, components, component_temp, touched)
            dirty_components.add(op.target_id)
        elif isinstance(op, ComponentRetype):
            _retype(index, op, components, touched)
            dirty_components.add(op.target_id)

    for index, op in indexed:
        if isinstance(op, EdgeAdd):
            edge = _add_connection(
                index,
                op,
                connection_id=allocated_connections[index],
                components=components,
                temp=component_temp,
                revision=revision,
                org_id=org_id,
                architecture_id=architecture_id,
                touched=touched,
            )
            connections[edge.id] = edge
            dirty_connections.add(edge.id)

    removed_component_ids: list[UUID] = []
    removed_connection_ids: list[UUID] = []

    for index, op in indexed:
        if isinstance(op, EdgeRemove):
            _remove_connection(index, op, connections, revision, touched)
            dirty_connections.add(op.target_id)
            removed_connection_ids.append(op.target_id)

    for index, op in indexed:
        if isinstance(op, ComponentRemove):
            cascaded = _remove_component(
                index, op, components, connections, revision=revision, touched=touched
            )
            dirty_components.add(op.target_id)
            dirty_connections.update(cascaded)
            removed_component_ids.append(op.target_id)
            removed_connection_ids.extend(sorted(cascaded))

    changed_components = {
        subject_id: components[subject_id]
        for subject_id in dirty_components
        if subject_id not in live.components
        or semantic_hash(components[subject_id]) != semantic_hash(live.components[subject_id])
    }
    changed_connections = {
        subject_id: connections[subject_id]
        for subject_id in dirty_connections
        if subject_id not in live.connections
        or content_hash(connection_document(connections[subject_id]))
        != content_hash(connection_document(live.connections[subject_id]))
    }

    id_map: dict[str, tuple[GraphSubject, UUID]] = {
        temp: (GraphSubject.COMPONENT, subject_id) for temp, subject_id in component_temp.items()
    }
    id_map.update(
        {temp: (GraphSubject.CONNECTION, subject_id) for temp, subject_id in connection_temp.items()}
    )

    return Plan(
        revision=revision,
        components=changed_components,
        connections=changed_connections,
        removed_component_ids=removed_component_ids,
        removed_connection_ids=removed_connection_ids,
        id_map=id_map,
        resolved_ops=_resolve_ops(
            indexed,
            allocated_components=allocated_components,
            allocated_connections=allocated_connections,
            component_temp=component_temp,
        ),
        touched_paths=touched,
        changed_component_ids=list(changed_components),
        changed_connection_ids=list(changed_connections),
    )


# --- passes -----------------------------------------------------------------------------------


def _allocate_ids(
    indexed: list[tuple[int, ChangeOp]],
    *,
    component_temp: dict[str, UUID],
    connection_temp: dict[str, UUID],
    allocated_components: dict[int, UUID],
    allocated_connections: dict[int, UUID],
) -> None:
    """First pass: ids exist before any reference is resolved, so order never matters."""
    for index, op in indexed:
        if isinstance(op, ComponentAdd):
            if op.component.id is not None:
                raise PlanError(
                    "Component ids are server-assigned; omit `id` on component.add",
                    path=f"/ops/{index}/component/id",
                )
            subject_id = new_id()
            allocated_components[index] = subject_id
            _register_temp(component_temp, op.component.temp_id, subject_id, index, "component")
        elif isinstance(op, EdgeAdd):
            if op.edge.id is not None:
                raise PlanError(
                    "Connection ids are server-assigned; omit `id` on edge.add",
                    code=ERROR_INVALID_EDGE,
                    path=f"/ops/{index}/edge/id",
                )
            subject_id = new_id()
            allocated_connections[index] = subject_id
            _register_temp(connection_temp, op.edge.temp_id, subject_id, index, "edge")


def _register_temp(
    registry: dict[str, UUID], temp_id: str | None, subject_id: UUID, index: int, what: str
) -> None:
    if temp_id is None:
        return
    if not temp_id or temp_id in registry:
        raise PlanError(
            f"Duplicate tempId {temp_id!r}: each {what} needs a unique temp id",
            path=f"/ops/{index}/{what}/tempId",
        )
    registry[temp_id] = subject_id


def _add_component(
    index: int,
    op: ComponentAdd,
    *,
    component_id: UUID,
    components: dict[UUID, Component],
    temp: dict[str, UUID],
    revision: int,
    org_id: UUID,
    architecture_id: UUID,
    touched: list[TouchedPath],
) -> None:
    draft = op.component
    parent_id = _resolve_component_ref(draft.parent_id, temp, path=f"/ops/{index}/component/parentId")
    owned_by_id = _resolve_component_ref(draft.owned_by_id, temp, path=f"/ops/{index}/component/ownedById")
    components[component_id] = Component(
        id=component_id,
        org_id=org_id,
        architecture_id=architecture_id,
        handle=draft.handle,
        name=draft.name or draft.handle,
        resource_type_key=draft.kind,
        canonical_kind_id=draft.canonical_kind,
        parent_id=parent_id,
        owned_by_id=owned_by_id,
        overrides=dict(draft.overrides),
        tags=dict(draft.tags),
        ownership=draft.ownership,
        source_refs=list(draft.source_refs),
        extensions=dict(draft.extensions),
        lifecycle=Lifecycle.ACTIVE,
        created_revision=revision,
        updated_revision=revision,
    )
    touched.append(TouchedPath(GraphSubject.COMPONENT, component_id, "/", index))
    # An add authors every field, so the field-level provenance starts as "this actor wrote it".
    # Without these rows a later import could silently overwrite `overrides.multi_az` (08 §7.2).
    for key in sorted(draft.overrides):
        touched.append(TouchedPath(GraphSubject.COMPONENT, component_id, f"/overrides/{key}", index))


def _update_component(
    index: int,
    op: ComponentUpdate,
    components: dict[UUID, Component],
    touched: list[TouchedPath],
) -> None:
    component = _live_component(index, op.target_id, components)
    normalized = _normalize_path(op.path, _COMPONENT_UPDATE_ROOTS, index, "component")
    if op.previous is not None:
        current = _value_at(component.model_dump(), normalized)
        if current is _MISSING or current != op.previous:
            raise PlanError(
                f"{op.path!r} changed since it was read (expected {op.previous!r})",
                path=f"/ops/{index}/previous",
            )
    document = component.model_dump()
    _apply_pointer(document, normalized, op.value, op.unset, index)
    try:
        updated = Component.model_validate(document)
    except ValidationError as exc:
        raise PlanError(
            f"{op.path!r} does not accept {op.value!r}: {exc.errors()[0]['msg']}",
            path=f"/ops/{index}/value",
        ) from exc
    components[op.target_id] = updated
    touched.append(TouchedPath(GraphSubject.COMPONENT, op.target_id, _clean_path(op.path), index))


def _reparent(
    index: int,
    op: ComponentReparent,
    components: dict[UUID, Component],
    temp: dict[str, UUID],
    touched: list[TouchedPath],
) -> None:
    component = _live_component(index, op.target_id, components)
    parent_id = _resolve_component_ref(op.parent_id, temp, path=f"/ops/{index}/parentId")
    updated = component.model_copy(deep=True)
    updated.parent_id = parent_id
    components[op.target_id] = updated
    touched.append(TouchedPath(GraphSubject.COMPONENT, op.target_id, "/parentId", index))


def _retype(
    index: int,
    op: ComponentRetype,
    components: dict[UUID, Component],
    touched: list[TouchedPath],
) -> None:
    component = _live_component(index, op.target_id, components)
    if op.previous is not None and component.resource_type_key != op.previous:
        raise PlanError(
            f"Expected kind {op.previous!r}, found {component.resource_type_key!r}",
            path=f"/ops/{index}/previous",
        )
    updated = component.model_copy(deep=True)
    updated.resource_type_key = op.kind
    updated.canonical_kind_id = None  # validation re-derives it from the catalog
    components[op.target_id] = updated
    touched.append(TouchedPath(GraphSubject.COMPONENT, op.target_id, "/kind", index))


def _add_connection(
    index: int,
    op: EdgeAdd,
    *,
    connection_id: UUID,
    components: dict[UUID, Component],
    temp: dict[str, UUID],
    revision: int,
    org_id: UUID,
    architecture_id: UUID,
    touched: list[TouchedPath],
) -> Connection:
    draft = op.edge
    from_id = _resolve_component_ref(draft.from_id, temp, path=f"/ops/{index}/edge/fromId")
    to_id = _resolve_component_ref(draft.to_id, temp, path=f"/ops/{index}/edge/toId")
    for endpoint in (from_id, to_id):
        if endpoint is None or endpoint not in components:
            raise PlanError(
                "Both edge endpoints must be components of this architecture",
                code=ERROR_INVALID_EDGE,
                path=f"/ops/{index}/edge",
            )
    connection = Connection(
        id=connection_id,
        org_id=org_id,
        architecture_id=architecture_id,
        from_component_id=from_id,
        to_component_id=to_id,
        intent=draft.intent,
        protocol=draft.protocol,
        port=draft.port,
        actions=list(draft.actions),
        config=dict(draft.config),
        lifecycle=Lifecycle.ACTIVE,
        created_revision=revision,
        updated_revision=revision,
    )
    touched.append(TouchedPath(GraphSubject.CONNECTION, connection_id, "/", index))
    return connection


def _update_connection(
    index: int,
    op: EdgeUpdate,
    connections: dict[UUID, Connection],
    touched: list[TouchedPath],
) -> None:
    connection = _live_connection(index, op.target_id, connections)
    normalized = _normalize_path(op.path, _EDGE_UPDATE_ROOTS, index, "edge")
    document = connection.model_dump()
    _apply_pointer(document, normalized, op.value, op.unset, index)
    try:
        updated = Connection.model_validate(document)
    except ValidationError as exc:
        raise PlanError(
            f"{op.path!r} does not accept {op.value!r}: {exc.errors()[0]['msg']}",
            code=ERROR_INVALID_EDGE,
            path=f"/ops/{index}/value",
        ) from exc
    connections[op.target_id] = updated
    touched.append(TouchedPath(GraphSubject.CONNECTION, op.target_id, _clean_path(op.path), index))


def _remove_connection(
    index: int,
    op: EdgeRemove,
    connections: dict[UUID, Connection],
    revision: int,
    touched: list[TouchedPath],
) -> None:
    _live_connection(index, op.target_id, connections)
    connections[op.target_id] = _deleted_connection(connections[op.target_id], revision)
    touched.append(TouchedPath(GraphSubject.CONNECTION, op.target_id, "/", index))


def _remove_component(
    index: int,
    op: ComponentRemove,
    components: dict[UUID, Component],
    connections: dict[UUID, Connection],
    *,
    revision: int,
    touched: list[TouchedPath],
) -> set[UUID]:
    """Soft delete the component and every live edge that touches it (WH13)."""
    component = _live_component(index, op.target_id, components)
    now = utcnow()
    deleted = component.model_copy(deep=True)
    deleted.lifecycle = Lifecycle.DELETED
    deleted.deleted_at = now
    deleted.updated_revision = revision
    components[op.target_id] = deleted
    touched.append(TouchedPath(GraphSubject.COMPONENT, op.target_id, "/", index))

    cascaded: set[UUID] = set()
    for connection_id, connection in list(connections.items()):
        if connection.lifecycle == Lifecycle.DELETED:
            continue
        if op.target_id in (connection.from_component_id, connection.to_component_id):
            connections[connection_id] = _deleted_connection(connection, revision, now=now)
            touched.append(TouchedPath(GraphSubject.CONNECTION, connection_id, "/", index))
            cascaded.add(connection_id)
    return cascaded


# --- helpers ----------------------------------------------------------------------------------


def _deleted_connection(connection: Connection, revision: int, *, now: datetime | None = None) -> Connection:
    deleted = connection.model_copy(deep=True)
    deleted.lifecycle = Lifecycle.DELETED
    deleted.deleted_at = now or utcnow()
    deleted.updated_revision = revision
    return deleted


def _live_component(index: int, subject_id: UUID, components: dict[UUID, Component]) -> Component:
    component = components.get(subject_id)
    if component is None or component.lifecycle == Lifecycle.DELETED:
        raise PlanError(
            f"Component {subject_id} is not part of this architecture",
            path=f"/ops/{index}/targetId",
        )
    return component


def _live_connection(index: int, subject_id: UUID, connections: dict[UUID, Connection]) -> Connection:
    connection = connections.get(subject_id)
    if connection is None or connection.lifecycle == Lifecycle.DELETED:
        raise PlanError(
            f"Connection {subject_id} is not part of this architecture",
            code=ERROR_INVALID_EDGE,
            path=f"/ops/{index}/targetId",
        )
    return connection


def _resolve_component_ref(ref: UUID | str | None, temp: dict[str, UUID], *, path: str) -> UUID | None:
    """A temp id resolves through the map; a raw UUID string is already an id.

    Pydantic's smart union keeps a UUID-shaped ``str`` as a ``str`` (exact match wins), and callers
    that parse their own op dicts hit exactly that, so both shapes are accepted here.
    """
    if ref is None:
        return None
    if isinstance(ref, UUID):
        return ref
    try:
        return UUID(ref)
    except ValueError:
        pass
    resolved = temp.get(ref)
    if resolved is None:
        raise PlanError(f"Unknown temp id {ref!r}", path=path)
    return resolved


def _clean_path(path: str) -> str:
    return "/" + "/".join(segment for segment in path.strip("/").split("/") if segment)


def _normalize_path(path: str, roots: Mapping[str, str], index: int, what: str) -> str:
    segments = [segment for segment in path.strip("/").split("/") if segment]
    if not path.startswith("/") or not segments:
        raise PlanError(f"{path!r} is not a JSON Pointer", path=f"/ops/{index}/path")
    if what == "component" and segments[0] == "parentId":
        raise PlanError(
            "containment changes use component.reparent, not component.update",
            path=f"/ops/{index}/path",
        )
    field = roots.get(segments[0])
    if field is None:
        allowed = ", ".join(sorted(roots))
        raise PlanError(
            f"{segments[0]!r} is not editable through {what}.update; allowed roots: {allowed}",
            path=f"/ops/{index}/path",
        )
    return "/" + "/".join([field, *segments[1:]])


def _apply_pointer(document: dict[str, Any], path: str, value: Any, unset: bool, index: int) -> None:
    segments = path.strip("/").split("/")
    if unset and len(segments) == 1:
        raise PlanError(
            f"{path!r} cannot be unset: it is a whole field",
            path=f"/ops/{index}/unset",
        )
    cursor: Any = document
    for segment in segments[:-1]:
        node = cursor.get(segment) if isinstance(cursor, dict) else None
        if not isinstance(node, dict):
            if unset:
                return
            node = {}
            cursor[segment] = node
        cursor = node
    leaf = segments[-1]
    if unset:
        cursor.pop(leaf, None)
    else:
        cursor[leaf] = value


def _value_at(document: dict[str, Any], path: str) -> Any:
    cursor: Any = document
    for segment in path.strip("/").split("/"):
        if not isinstance(cursor, dict) or segment not in cursor:
            return _MISSING
        cursor = cursor[segment]
    return cursor


def _resolve_ops(
    indexed: list[tuple[int, ChangeOp]],
    *,
    allocated_components: dict[int, UUID],
    allocated_connections: dict[int, UUID],
    component_temp: dict[str, UUID],
) -> list[ChangeOp]:
    """The change-log copy: temp ids kept for the id map, real ids filled in."""
    resolved: list[ChangeOp] = []
    for index, op in indexed:
        if isinstance(op, ComponentAdd):
            parent_id = _resolve_component_ref(
                op.component.parent_id, component_temp, path=f"/ops/{index}/component/parentId"
            )
            owned_by_id = _resolve_component_ref(
                op.component.owned_by_id, component_temp, path=f"/ops/{index}/component/ownedById"
            )
            component = op.component.model_copy(
                update={"id": allocated_components[index], "parent_id": parent_id, "owned_by_id": owned_by_id}
            )
            resolved.append(op.model_copy(update={"component": component}))
        elif isinstance(op, EdgeAdd):
            draft = op.edge.model_copy(
                update={
                    "id": allocated_connections[index],
                    "from_id": _resolve_component_ref(
                        op.edge.from_id, component_temp, path=f"/ops/{index}/edge/fromId"
                    ),
                    "to_id": _resolve_component_ref(
                        op.edge.to_id, component_temp, path=f"/ops/{index}/edge/toId"
                    ),
                }
            )
            resolved.append(op.model_copy(update={"edge": draft}))
        elif isinstance(op, ComponentReparent):
            resolved.append(
                op.model_copy(
                    update={
                        "parent_id": _resolve_component_ref(
                            op.parent_id, component_temp, path=f"/ops/{index}/parentId"
                        )
                    }
                )
            )
        else:
            resolved.append(op)
    return resolved


def _as_str(value: UUID | None) -> str | None:
    return None if value is None else str(value)


def component_value(component: Component, path: str) -> Any:
    """Current value at an API-shaped pointer (the ``ours`` side of a conflict)."""
    if path == "/":
        return content_document(component)
    normalized = _normalize_path(path, _COMPONENT_UPDATE_ROOTS, 0, "component")
    value = _value_at(component.model_dump(), normalized)
    return None if value is _MISSING else value

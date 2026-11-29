"""Restore: turn a version manifest into the ops that would bring the head back to it.

Pure. Restoring never overwrites the head — the caller wraps these ops in a proposal, which a
person accepts through the normal pipeline (I7).

Identity is preserved where it can be: a component that still exists is updated in place. A
component that was deleted comes back under a **new** id (ids are assigned by the server, and the
manifest stores revision documents, not identity), so everything that references it in the same
restore uses a generated ``tempId``.
"""

from typing import Any
from uuid import UUID

from app.modules.versions.ports.outbound import CurrentGraph, RevisionDoc

_COMPONENT_SCALARS = ("handle", "name", "lifecycle")
_COMPONENT_MAPS = ("overrides", "tags")
_COMPONENT_DOCUMENTS = ("ownership", "sourceRefs", "extensions")


def build_restore_ops(current: CurrentGraph, documents: list[RevisionDoc]) -> list[dict[str, Any]]:
    """Ops that move the current graph to the manifest these documents belong to."""
    targets = {doc.subject_id: doc for doc in documents if doc.subject_type == "component"}
    target_edges = {doc.subject_id: doc for doc in documents if doc.subject_type == "connection"}

    added = {subject_id: f"restore{index}" for index, subject_id in enumerate(targets)}
    added = {subject_id: temp for subject_id, temp in added.items() if subject_id not in current.components}

    ops: list[dict[str, Any]] = []
    for subject_id, document in targets.items():
        if subject_id in current.components:
            continue
        ops.append(
            {
                "op": "component.add",
                "component": {
                    "tempId": added[subject_id],
                    **_add_payload(document.document, added),
                },
            }
        )

    for subject_id, document in targets.items():
        node = current.components.get(subject_id)
        if node is None or node.revision_id == document.revision_id:
            continue
        ops.extend(_component_diff(subject_id, node.document, document.document))

    for subject_id, document in target_edges.items():
        edge = current.connections.get(subject_id)
        if edge is not None and edge.revision_id == document.revision_id:
            continue
        if edge is not None:
            ops.append({"op": "edge.remove", "targetId": str(subject_id)})
        ops.append({"op": "edge.add", "edge": _edge_payload(document.document, added)})

    for subject_id in current.connections:
        if subject_id not in target_edges:
            ops.append({"op": "edge.remove", "targetId": str(subject_id)})

    for subject_id in current.components:
        if subject_id not in targets:
            ops.append({"op": "component.remove", "targetId": str(subject_id)})
    return ops


# --- payloads ----------------------------------------------------------------------------------


def _add_payload(document: dict[str, Any], added: dict[UUID, str]) -> dict[str, Any]:
    return {
        "handle": document.get("handle"),
        "name": document.get("name"),
        "kind": document.get("kind"),
        "parentId": _reference(document.get("parentId"), added),
        "overrides": document.get("overrides") or {},
        "tags": document.get("tags") or {},
        "ownership": document.get("ownership"),
        "sourceRefs": document.get("sourceRefs") or [],
        "extensions": document.get("extensions") or {},
    }


def _edge_payload(document: dict[str, Any], added: dict[UUID, str]) -> dict[str, Any]:
    return {
        "fromId": _reference(document.get("fromId"), added),
        "toId": _reference(document.get("toId"), added),
        "intent": document.get("intent"),
        "protocol": document.get("protocol"),
        "port": document.get("port"),
        "actions": document.get("actions") or [],
        "config": document.get("config") or {},
    }


def _component_diff(subject_id: UUID, before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    ops: list[dict[str, Any]] = []
    for field in _COMPONENT_SCALARS:
        if before.get(field) == after.get(field):
            continue
        if field == "lifecycle" and after.get(field) == "deleted":
            continue  # a version never contains a deleted component; use component.remove
        ops.append(_update(subject_id, f"/{field}", after.get(field)))

    for field in _COMPONENT_MAPS:
        old_map = before.get(field) or {}
        new_map = after.get(field) or {}
        for key, value in new_map.items():
            if old_map.get(key) != value:
                ops.append(_update(subject_id, f"/{field}/{key}", value))
        for key in old_map.keys() - new_map.keys():
            ops.append(_unset(subject_id, f"/{field}/{key}"))

    for field in _COMPONENT_DOCUMENTS:
        if (before.get(field) or None) != (after.get(field) or None):
            ops.append(_update(subject_id, f"/{field}", after.get(field)))

    if _text(before.get("parentId")) != _text(after.get("parentId")):
        ops.append(
            {
                "op": "component.reparent",
                "targetId": str(subject_id),
                "parentId": _text(after.get("parentId")),
            }
        )
    return ops


def _update(subject_id: UUID, path: str, value: Any) -> dict[str, Any]:
    return {
        "op": "component.update",
        "targetId": str(subject_id),
        "path": path,
        "value": value,
    }


def _unset(subject_id: UUID, path: str) -> dict[str, Any]:
    return {"op": "component.update", "targetId": str(subject_id), "path": path, "unset": True}


def _reference(value: Any, added: dict[UUID, str]) -> str | None:
    """A new component is referenced by its temp id; an existing one by its id."""
    text = _text(value)
    if text is None:
        return None
    try:
        subject_id = UUID(text)
    except ValueError:
        return text
    return added.get(subject_id, text)


def _text(value: Any) -> str | None:
    return None if value is None else str(value)

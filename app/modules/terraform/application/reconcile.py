"""Reconcile an imported plan against the live head: the git → platform half of a two-way sync.

``build_import`` maps a plan into *additions* only, which is right for a first import and wrong
for every later one (the same handles again → "handle already used"). ``reconcile`` turns the same
``ImportPlan`` into the ops that make the head match the repository:

* **match** each imported resource to a head component, in order of confidence:
  1. the ``octopoda:component`` tag the exporter stamps on every taggable resource,
  2. the address the platform last rendered for a component (``ExportBaseline.components``),
  3. a ``terraform`` ``sourceRef`` with the same address (and root, when recorded),
  4. the same ``(kind, handle)``;
* **update** matched components field by field. For what the platform exported this is a
  three-way merge: only attributes that differ from what the platform *pushed*
  (``ExportBaseline.values``) are human edits — renderer-derived values never churn. For
  hand-written roots it compares with the head's effective value (overrides → injected →
  catalog defaults) and only sets, never unsets;
* **add** what did not match (``component.add``/``edge.add`` with temp ids, like an import);
  unmatched addresses the platform itself rendered (glue: policies, permissions, aliases) are
  ignored;
* **remove** head components the repository no longer declares — *only* those this root owns:
  a ``terraform`` sourceRef under this root, or a component the platform last exported here.
  A platform-only component that was never exported is never removed by git.

Empty ``ops`` means the repository and the head agree ("in sync"). Pure: no I/O.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import UUID

from app.core.ids import IdPrefix, decode
from app.modules.terraform.application.dto import ImportPlan, MappedComponent
from app.modules.terraform.application.importer import GENERIC_KIND
from app.modules.terraform.ports.outbound import KindRule, VersionSnapshot

#: Tags the exporter adds; they identify, they are not the component's own tags.
EXPORT_TAGS = frozenset({"octopoda:managed", "octopoda:component"})
COMPONENT_TAG = "octopoda:component"


@dataclass(frozen=True)
class ExportBaseline:
    """What the platform last pushed to a managed root (stored with the export).

    ``components``: rendered address → component id (``HclModuleDTO.addresses``).
    ``generated``: every address the export declared, glue included (``rendered_addresses``).
    ``values``: rendered address → the overrides the importer reads back from the export's own
    plan — the merge base, so only a person's edit in git counts as a change.
    """

    components: Mapping[str, UUID] = field(default_factory=dict)
    generated: frozenset[str] = frozenset()
    values: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    @property
    def component_ids(self) -> set[UUID]:
        return set(self.components.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            "components": {address: str(cid) for address, cid in sorted(self.components.items())},
            "generated": sorted(self.generated),
            "values": {address: dict(values) for address, values in sorted(self.values.items())},
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> ExportBaseline | None:
        if not data:
            return None
        return cls(
            components={str(a): UUID(str(c)) for a, c in (data.get("components") or {}).items()},
            generated=frozenset(str(a) for a in data.get("generated") or ()),
            values={str(a): dict(v) for a, v in (data.get("values") or {}).items()},
        )


def export_baseline(
    addresses: Mapping[str, UUID], files: Mapping[str, str], plan: ImportPlan | None = None
) -> ExportBaseline:
    """Build the baseline at export time from the rendered module (and the import of its plan)."""
    return ExportBaseline(
        components=dict(addresses),
        generated=frozenset(rendered_addresses(files)),
        values={c.address: dict(c.overrides) for c in plan.components} if plan is not None else {},
    )


@dataclass(frozen=True, slots=True)
class HeadComponent:
    id: UUID
    handle: str
    kind: str
    overrides: dict[str, Any]
    injected: dict[str, Any]
    tags: dict[str, str]
    parent_id: UUID | None
    source_refs: list[dict[str, Any]]


@dataclass(frozen=True, slots=True)
class HeadEdge:
    id: UUID
    from_id: UUID
    to_id: UUID
    intent: str


@dataclass(frozen=True, slots=True)
class Match:
    address: str
    component_id: UUID
    how: str  # 'tag' | 'address' | 'handle'


@dataclass(frozen=True)
class ReconcilePlan:
    ops: list[dict[str, Any]]
    matched: tuple[Match, ...] = ()
    added: tuple[str, ...] = ()  # imported addresses
    updated: tuple[UUID, ...] = ()
    removed: tuple[UUID, ...] = ()
    edges_added: int = 0
    edges_removed: int = 0
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def in_sync(self) -> bool:
        return not self.ops

    def summary(self) -> dict[str, Any]:
        return {
            "inSync": self.in_sync,
            "matched": len(self.matched),
            "added": len(self.added),
            "updated": len(self.updated),
            "removed": len(self.removed),
            "edgesAdded": self.edges_added,
            "edgesRemoved": self.edges_removed,
            "matchedBy": {
                how: sum(1 for item in self.matched if item.how == how)
                for how in ("tag", "export", "address", "handle")
            },
        }


def head_from_snapshot(snapshot: VersionSnapshot) -> tuple[list[HeadComponent], list[HeadEdge]]:
    """Read the head documents (``WarehouseDraftGraphs.head``) into reconcile's shape."""
    components = [
        HeadComponent(
            id=item.subject_id,
            handle=str(item.document.get("handle") or ""),
            kind=str(item.document.get("kind") or ""),
            overrides=dict(item.document.get("overrides") or {}),
            injected=dict(item.document.get("injected") or {}),
            tags={str(k): str(v) for k, v in (item.document.get("tags") or {}).items()},
            parent_id=_uuid(item.document.get("parentId")),
            source_refs=list(item.document.get("sourceRefs") or []),
        )
        for item in snapshot.components
    ]
    edges = [
        HeadEdge(
            id=item.subject_id,
            from_id=UUID(str(item.document["fromId"])),
            to_id=UUID(str(item.document["toId"])),
            intent=str(item.document.get("intent") or ""),
        )
        for item in snapshot.connections
        if item.document.get("fromId") and item.document.get("toId")
    ]
    return components, edges


def reconcile(
    imported: ImportPlan,
    head: Iterable[HeadComponent],
    head_edges: Iterable[HeadEdge],
    kinds: Mapping[str, KindRule | None],
    *,
    root: str = ".",
    baseline: ExportBaseline | None = None,
) -> ReconcilePlan:
    """``baseline``: what the platform last pushed to this root (``None`` for hand-written roots)."""
    head_list = list(head)
    by_id = {component.id: component for component in head_list}
    root = _root(root)
    base = baseline or ExportBaseline()
    exported = base.component_ids
    glue = set(base.generated)

    matches = _match(imported.components, head_list, root, base.components)
    resolved: dict[str, UUID] = {match.address: match.component_id for match in matches}
    how = {match.address: match.how for match in matches}
    ignored = tuple(
        component.address
        for component in imported.components
        if component.address not in resolved and component.address in glue
    )
    imported = _without(imported, set(ignored))
    by_address = {component.address: component for component in imported.components}

    ops: list[dict[str, Any]] = []
    added: list[str] = []
    temp: dict[str, str] = {}
    # 1. additions (temp ids), in import order so parents come first like build_import's ops
    for component in imported.components:
        if component.address in resolved:
            continue
        temp[component.address] = component.temp_id
        added.append(component.address)
        ops.append({"op": "component.add", "component": _draft(component, by_address, resolved, temp, root)})

    # 2. updates on matched components
    updated: list[UUID] = []
    for component in imported.components:
        target_id = resolved.get(component.address)
        if target_id is None:
            continue
        current = by_id[target_id]
        changes = _component_updates(
            component,
            current,
            kinds.get(component.type_key),
            root,
            managed=how[component.address] in {"tag", "export"} or target_id in exported,
            pushed=base.values.get(component.address),
        )
        parent_ref = _parent_ref(component, by_address, resolved, temp)
        if parent_ref is not None and parent_ref != current.parent_id:
            changes.append(
                {
                    "op": "component.reparent",
                    "targetId": str(target_id),
                    "parentId": str(parent_ref) if isinstance(parent_ref, UUID) else parent_ref,
                }
            )
        if changes:
            updated.append(target_id)
            ops.extend(changes)

    # 3. edges: imported edges between resolved ids vs head edges among this root's components
    owned = {
        component.id for component in head_list if _owned_by_root(component, root) or component.id in exported
    }
    kept = set(resolved.values())
    removed = sorted(owned - kept, key=str)

    def endpoint(address: str) -> UUID | str:
        return resolved.get(address) or temp[address]

    # Edges are *inferred* from references and cannot express every intent the platform knows
    # (e.g. ``uses_identity`` vs ``secured_by``), so git only adds a connection between two
    # components that have none yet, and only drops connections by cascading a removal.
    connected = {frozenset((edge.from_id, edge.to_id)) for edge in head_edges}
    edges_added = 0
    for edge in imported.edges:
        source, target = endpoint(edge.from_address), endpoint(edge.to_address)
        if isinstance(source, UUID) and isinstance(target, UUID):
            pair = frozenset((source, target))
            if pair in connected:
                continue
            connected.add(pair)
        edges_added += 1
        ops.append(
            {
                "op": "edge.add",
                "edge": {
                    "tempId": edge.temp_id,
                    "fromId": str(source),
                    "toId": str(target),
                    "intent": edge.intent,
                    "actions": list(edge.actions),
                },
            }
        )
    removed_set = set(removed)
    edges_removed = sum(
        1 for edge in head_edges if edge.from_id in removed_set or edge.to_id in removed_set
    )  # cascaded by component.remove

    # 4. removals last (children before parents is not needed: remove cascades edges only)
    ops.extend({"op": "component.remove", "targetId": str(component_id)} for component_id in removed)
    return ReconcilePlan(
        ops=ops,
        matched=tuple(matches),
        added=tuple(added),
        updated=tuple(updated),
        removed=tuple(removed),
        edges_added=edges_added,
        edges_removed=edges_removed,
        notes=(f"{len(ignored)} platform-generated resources ignored",) if ignored else (),
    )


def _without(imported: ImportPlan, addresses: set[str]) -> ImportPlan:
    if not addresses:
        return imported
    return replace(
        imported,
        components=[c for c in imported.components if c.address not in addresses],
        edges=[
            e for e in imported.edges if e.from_address not in addresses and e.to_address not in addresses
        ],
    )


# --- matching ----------------------------------------------------------------------------------


def _match(
    imported: list[MappedComponent],
    head: list[HeadComponent],
    root: str,
    rendered: Mapping[str, UUID],
) -> list[Match]:
    ids = {component.id for component in head}
    by_address: dict[str, UUID] = {}
    by_handle: dict[tuple[str, str], UUID] = {}
    for existing in head:
        for ref in existing.source_refs:
            if ref.get("type") == "terraform" and ref.get("address") and _ref_root(ref) in {root, None}:
                by_address.setdefault(str(ref["address"]), existing.id)
        by_handle.setdefault((existing.kind, existing.handle), existing.id)
    taken: set[UUID] = set()
    matches: list[Match] = []
    for how in ("tag", "export", "address", "handle"):
        for component in imported:
            if any(match.address == component.address for match in matches):
                continue
            candidate: UUID | None = None
            if how == "tag":
                candidate = _tag_id(component.tags.get(COMPONENT_TAG))
                candidate = candidate if candidate in ids else None
            elif how == "export":
                candidate = rendered.get(component.address)
                candidate = candidate if candidate in ids else None
            elif how == "address":
                candidate = by_address.get(component.address)
            else:
                candidate = by_handle.get((component.kind, component.handle))
            if candidate is not None and candidate not in taken:
                taken.add(candidate)
                matches.append(Match(component.address, candidate, how))
    return matches


# --- updates -----------------------------------------------------------------------------------


def _component_updates(
    component: MappedComponent,
    current: HeadComponent,
    rule: KindRule | None,
    root: str,
    *,
    managed: bool = False,
    pushed: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """What the repository changed for one matched component.

    With ``pushed`` (the merge base) an attribute changed iff the repository's value differs
    from what the platform pushed; a removed attribute is unset. Without it, compare with the
    head's effective value and never unset: attributes rendered as references
    (``kms_key_id = aws_kms_key.x.arn``) do not come back as values."""
    target = str(current.id)
    ops: list[dict[str, Any]] = []
    if current.kind == GENERIC_KIND and component.kind != GENERIC_KIND:
        ops.append(
            {"op": "component.retype", "targetId": target, "kind": component.kind, "previous": GENERIC_KIND}
        )
    skip = {*component.redacted, "tags"}
    defaults = dict(rule.defaults) if rule is not None else {}
    if pushed is not None:
        # Changed since the push, and not already on the platform: once a repository edit is
        # applied the merge base still differs until the next export, so it must not re-apply.
        changes = [
            (key, value)
            for key, value in _three_way(component.overrides, pushed, skip)
            if not _same(value, _effective(current, defaults, key))
        ]
    else:
        changes = _against_head(component.overrides, current, defaults, skip, managed=managed)
    ops.extend(_override_op(target, key, value) for key, value in changes)
    ops.extend(_tag_ops(target, component.tags, current.tags))
    if managed:
        return ops  # identity comes from the export; managed-folder addresses are derived, not recorded
    refs = _merged_refs(current.source_refs, component.source_refs, root)
    if not _same_refs(refs, current.source_refs):
        ops.append({"op": "component.update", "targetId": target, "path": "/sourceRefs", "value": refs})
    return ops


def _three_way(theirs: Mapping[str, Any], base: Mapping[str, Any], skip: set[str]) -> list[tuple[str, Any]]:
    """Keys whose repository value differs from what the platform pushed (``_MISSING`` = unset)."""
    return [
        (key, theirs.get(key, _MISSING))
        for key in sorted(set(theirs) | set(base))
        if key not in skip and not _same(theirs.get(key, _MISSING), base.get(key, _MISSING))
    ]


def _against_head(
    theirs: Mapping[str, Any],
    current: HeadComponent,
    defaults: Mapping[str, Any],
    skip: set[str],
    *,
    managed: bool,
) -> list[tuple[str, Any]]:
    changes: list[tuple[str, Any]] = []
    for key, value in sorted(theirs.items()):
        if key in skip:
            continue
        effective = _effective(current, defaults, key)
        if managed and effective is _MISSING:
            continue  # rendered by the exporter (derived), not a person's edit
        if effective is _MISSING or not _same(effective, value):
            changes.append((key, value))
    return changes


def _override_op(target: str, key: str, value: Any) -> dict[str, Any]:
    path = f"/overrides/{key}"
    if value is _MISSING:
        return {"op": "component.update", "targetId": target, "path": path, "unset": True}
    return {"op": "component.update", "targetId": target, "path": path, "value": value}


def _tag_ops(target: str, imported: Mapping[str, str], current: Mapping[str, str]) -> list[dict[str, Any]]:
    wanted = {k: v for k, v in imported.items() if k not in EXPORT_TAGS}
    have = {k: v for k, v in current.items() if k not in EXPORT_TAGS}
    ops: list[dict[str, Any]] = [
        {"op": "component.update", "targetId": target, "path": f"/tags/{key}", "value": value}
        for key, value in sorted(wanted.items())
        if have.get(key) != value
    ]
    if imported:  # an untaggable resource says nothing about the component's tags
        ops += [
            {"op": "component.update", "targetId": target, "path": f"/tags/{key}", "unset": True}
            for key in sorted(set(have) - set(wanted))
        ]
    return ops


_MISSING = object()


def _same(left: Any, right: Any) -> bool:
    """Equal values, treating JSON documents in strings (IAM policies) by content."""
    return bool(_canonical(left) == _canonical(right))


def _canonical(value: Any) -> Any:
    if isinstance(value, str) and value[:1] in "{[":
        try:
            return _canonical(json.loads(value))
        except ValueError:
            return value
    if isinstance(value, dict):
        return {key: _canonical(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_canonical(item) for item in value]
    return value


def _effective(current: HeadComponent, defaults: Mapping[str, Any], key: str) -> Any:
    for source in (current.overrides, current.injected, defaults):
        if key in source:
            return source[key]
    return _MISSING


def _merged_refs(
    current: list[dict[str, Any]], imported: list[dict[str, Any]], root: str
) -> list[dict[str, Any]]:
    """Keep other roots' and non-terraform refs; this root's terraform refs become the imported ones."""
    others = [
        ref for ref in current if not (ref.get("type") == "terraform" and _ref_root(ref) in {root, None})
    ]
    mine = [{**ref, "root": root} for ref in imported]
    return [*others, *mine]


def _same_refs(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> bool:
    """Equal as stored: the warehouse writes every model field (``file: null``, ``managedBy``…)
    and may reorder keys; an absent field and ``null`` are the same."""

    def canonical(refs: list[dict[str, Any]]) -> list[str]:
        return sorted(
            json.dumps({key: value for key, value in ref.items() if value is not None}, sort_keys=True)
            for ref in refs
        )

    return canonical(left) == canonical(right)


# --- additions ---------------------------------------------------------------------------------


def _draft(
    component: MappedComponent,
    by_address: Mapping[str, MappedComponent],
    resolved: Mapping[str, UUID],
    temp: Mapping[str, str],
    root: str,
) -> dict[str, Any]:
    tags = {k: v for k, v in component.tags.items() if k not in EXPORT_TAGS}
    draft: dict[str, Any] = {
        "tempId": component.temp_id,
        "handle": component.handle,
        "name": tags.get("Name") or component.handle,
        "kind": component.kind,
        "overrides": component.overrides,
        "tags": tags,
        "sourceRefs": [{**ref, "root": root} for ref in component.source_refs],
        "extensions": component.extensions,
    }
    parent = _parent_ref(component, by_address, resolved, temp)
    if parent is not None:
        draft["parentId"] = str(parent)
    if component.owner_address is not None:
        owner = resolved.get(component.owner_address) or by_address[component.owner_address].temp_id
        draft["ownedById"] = str(owner)
    return draft


def _parent_ref(
    component: MappedComponent,
    by_address: Mapping[str, MappedComponent],
    resolved: Mapping[str, UUID],
    temp: Mapping[str, str],
) -> UUID | str | None:
    if component.parent_address is None:
        return None
    if component.parent_address in resolved:
        return resolved[component.parent_address]
    return temp.get(component.parent_address) or by_address[component.parent_address].temp_id


# --- helpers -----------------------------------------------------------------------------------


def _owned_by_root(component: HeadComponent, root: str) -> bool:
    return any(
        ref.get("type") == "terraform" and ref.get("address") and _ref_root(ref) in {root, None}
        for ref in component.source_refs
    )


def _ref_root(ref: Mapping[str, Any]) -> str | None:
    value = ref.get("root")
    return _root(str(value)) if value is not None else None


def _root(value: str) -> str:
    cleaned = value.strip().strip("/")
    return cleaned or "."


def _tag_id(value: str | None) -> UUID | None:
    if not value:
        return None
    try:
        return decode(value, IdPrefix.COMPONENT)
    except ValueError:  # a hand-edited tag is just not a match
        return None


def _uuid(value: Any) -> UUID | None:
    if not value:
        return None
    try:
        return UUID(str(value))
    except ValueError:
        return None


_RESOURCE = re.compile(r'^resource\s+"([^"]+)"\s+"([^"]+)"', re.MULTILINE)


def rendered_addresses(files: Mapping[str, str]) -> set[str]:
    """Every resource address an exported module declares (root files and ``modules/<name>/``).

    Stored with each export so the next reconcile can tell platform glue from new resources."""
    addresses: set[str] = set()
    for path, text in files.items():
        if not path.endswith(".tf"):
            continue
        parts = path.split("/")
        prefix = f"module.{parts[1]}." if len(parts) >= 3 and parts[0] == "modules" else ""  # noqa: PLR2004
        if prefix == "" and len(parts) > 1:
            continue  # nested folders other than modules/<name>/ are not part of the root
        addresses.update(f"{prefix}{kind}.{name}" for kind, name in _RESOURCE.findall(text))
    return addresses


__all__ = [
    "EXPORT_TAGS",
    "ExportBaseline",
    "HeadComponent",
    "HeadEdge",
    "Match",
    "ReconcilePlan",
    "export_baseline",
    "head_from_snapshot",
    "reconcile",
    "rendered_addresses",
]

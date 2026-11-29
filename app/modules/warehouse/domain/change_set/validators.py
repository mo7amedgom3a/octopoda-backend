"""Graph and catalog validators (pure: the catalog arrives as a mapping of snapshots).

Three groups, in the order a client can act on them:

1. **support** — ops this module does not own (`layout`, `evidence`, `version`, `proposal`);
2. **subject rules** — handle shape/uniqueness, kind existence, required attributes (warnings);
3. **structure** — containment (allowed parent, cycle, children of a removal) and edges
   (endpoints live, intent allowed by the from-kind, actions allowed, no duplicate edge).

Every issue carries a stable code and an ``/ops/{index}/...`` path so a UI can point at the field.
"""

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from uuid import UUID

from app.modules.warehouse.domain.catalog import KindSnapshot
from app.modules.warehouse.domain.change_set import codes
from app.modules.warehouse.domain.change_set.ops import ChangeOp
from app.modules.warehouse.domain.change_set.pipeline import Plan
from app.modules.warehouse.domain.entities import Component, Connection
from app.modules.warehouse.domain.repositories import LiveGraph
from app.modules.warehouse.domain.value_objects import GraphSubject, Lifecycle, ValidationIssue
from app.shared.vocabulary import Severity

_HANDLE_PATTERN = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
_MAX_HANDLE = 128

#: Ops owned by another phase/module; the message names the owner so the client knows where to go.
_UNSUPPORTED_OPS: dict[str, tuple[str, str]] = {
    "layout.update": (
        "layout.update",
        "layout is presentation state and never bumps the graph revision (I6); "
        "use PUT /v1/architectures/{architecture}/layout",
    ),
    "version.create": (
        "version.create",
        "version snapshots land with the versions module in P3; applying this change set "
        "would bump the revision with no version to point at",
    ),
    "evidence.attach": (
        "evidence.attach",
        "evidence is append-only and never mutates the graph (P5); run a scan instead of "
        "attaching evidence through a change set",
    ),
    "proposal.resolve": (
        "proposal.resolve",
        "conflicts are resolved by POST /v1/change-sets/{changeSet}/resolve, not by an op",
    ),
}


def check_op_support(ops: Sequence[ChangeOp]) -> list[ValidationIssue]:
    """Reject the ops this module does not own (I6, P3/P5 cut lines)."""
    issues: list[ValidationIssue] = []
    for index, op in enumerate(ops):
        unsupported = _UNSUPPORTED_OPS.get(op.op)
        if unsupported is None:
            continue
        name, why = unsupported
        issues.append(
            _issue(
                codes.ERROR_INVALID_OP,
                f"{name} is not accepted by the warehouse: {why}",
                f"/ops/{index}/op",
            )
        )
    return issues


def validate(plan: Plan, live: LiveGraph, kinds: Mapping[str, KindSnapshot]) -> list[ValidationIssue]:
    """All structural issues for one plan; an empty list means it may be applied."""
    final_components = _final_components(plan, live)
    final_connections = _final_connections(plan, live)
    issues: list[ValidationIssue] = []
    issues += _component_issues(plan, kinds, final_components)
    issues += _containment_issues(plan, kinds, final_components)
    issues += _edge_issues(plan, kinds, final_components, final_connections)
    return issues


# --- subjects ---------------------------------------------------------------------------------


def _component_issues(
    plan: Plan, kinds: Mapping[str, KindSnapshot], final_components: Mapping[UUID, Component]
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    handle_counts = Counter(component.handle for component in final_components.values())

    for subject_id, component in plan.components.items():
        index = plan.origin_index(GraphSubject.COMPONENT, subject_id)
        if component.lifecycle == Lifecycle.DELETED:
            if subject_id not in plan.removed_component_ids:
                issues.append(
                    _issue(
                        codes.ERROR_INVALID_OP,
                        "lifecycle=deleted is not settable through component.update; use "
                        "component.remove so edges and children are handled",
                        f"/ops/{index}/value",
                    )
                )
            continue
        issues += _handle_issues(component, index, handle_counts)
        kind = kinds.get(component.resource_type_key)
        if kind is None:
            issues.append(
                _issue(
                    codes.ERROR_INVALID_KIND,
                    f"Unknown catalog kind {component.resource_type_key!r}",
                    f"/ops/{index}/component/kind",
                )
            )
            continue
        for attribute in kind.required_attrs:
            if attribute not in component.overrides:
                issues.append(
                    _issue(
                        codes.ERROR_INVALID_OP,
                        f"{component.resource_type_key} expects {attribute!r}; a parent link, "
                        "the handle or the exporter may supply it, so this is only a warning",
                        f"/ops/{index}/component/overrides/{attribute}",
                        severity=Severity.MEDIUM,
                        blocking=False,
                    )
                )
    return issues


def _handle_issues(component: Component, index: int, handle_counts: Counter[str]) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    if not component.handle or len(component.handle) > _MAX_HANDLE:
        issues.append(
            _issue(
                codes.ERROR_INVALID_OP,
                f"handle must be 1..{_MAX_HANDLE} characters",
                f"/ops/{index}/component/handle",
                target_id=component.id,
            )
        )
    elif not _HANDLE_PATTERN.match(component.handle):
        issues.append(
            _issue(
                codes.ERROR_INVALID_OP,
                f"handle {component.handle!r} must be lowercase letters, digits and dashes",
                f"/ops/{index}/component/handle",
                target_id=component.id,
            )
        )
    if handle_counts[component.handle] > 1:
        issues.append(
            _issue(
                codes.ERROR_INVALID_OP,
                f"handle {component.handle!r} is already used in this architecture",
                f"/ops/{index}/component/handle",
                target_id=component.id,
            )
        )
    return issues


def _containment_issues(
    plan: Plan, kinds: Mapping[str, KindSnapshot], final_components: Mapping[UUID, Component]
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    parents: dict[UUID, UUID | None] = {
        subject_id: component.parent_id for subject_id, component in final_components.items()
    }

    for subject_id, component in plan.components.items():
        if component.lifecycle == Lifecycle.DELETED:
            continue
        index = plan.origin_index(GraphSubject.COMPONENT, subject_id)
        kind = kinds.get(component.resource_type_key)
        parent = final_components.get(component.parent_id) if component.parent_id else None

        if component.parent_id is not None and parent is None:
            issues.append(
                _issue(
                    codes.ERROR_INVALID_PARENT,
                    "parent must be a live component of this architecture",
                    f"/ops/{index}/component/parentId",
                )
            )
        elif parent is not None and kind is not None and not kind.allowed_parents:
            issues.append(
                _issue(
                    codes.ERROR_INVALID_PARENT,
                    f"{component.resource_type_key} is a root kind and cannot have a parent",
                    f"/ops/{index}/component/parentId",
                    target_id=parent.id,
                )
            )
        elif (
            parent is not None and kind is not None and parent.resource_type_key not in (kind.allowed_parents)
        ):
            allowed = ", ".join(kind.allowed_parents)
            issues.append(
                _issue(
                    codes.ERROR_INVALID_PARENT,
                    f"{component.resource_type_key} cannot live inside "
                    f"{parent.resource_type_key}; allowed parents: {allowed}",
                    f"/ops/{index}/component/parentId",
                    target_id=parent.id,
                )
            )

        cycle = _cycle_from(subject_id, parents)
        if cycle is not None:
            issues.append(
                _issue(
                    codes.ERROR_CYCLE,
                    "containment cycle: " + " -> ".join(str(item) for item in cycle),
                    f"/ops/{index}/component/parentId",
                )
            )

        issues.extend(_ownership_issues(index, component, kinds, final_components))

    for removed in plan.removed_component_ids:
        children = [
            subject_id
            for subject_id, parent_id in parents.items()
            if parent_id == removed and subject_id not in plan.removed_component_ids
        ]
        if children:
            index = plan.origin_index(GraphSubject.COMPONENT, removed)
            issues.append(
                _issue(
                    codes.ERROR_INVALID_PARENT,
                    f"{len(children)} component(s) still live inside this one; remove or "
                    "reparent them in the same change set",
                    f"/ops/{index}/targetId",
                    target_id=removed,
                )
            )
    return issues


def _cycle_from(start: UUID, parents: Mapping[UUID, UUID | None]) -> list[UUID] | None:
    seen: list[UUID] = []
    cursor: UUID | None = start
    while cursor is not None:
        if cursor in seen:
            return [*seen, cursor]
        seen.append(cursor)
        cursor = parents.get(cursor)
        if cursor is not None and cursor not in parents:
            return None  # a dangling parent is INVALID_PARENT, not a cycle
    return None


def _ownership_issues(
    index: int,
    component: Component,
    kinds: Mapping[str, KindSnapshot],
    final_components: Mapping[UUID, Component],
) -> list[ValidationIssue]:
    """A companion must be a kind its owner declares (``companion_rules``), and never itself."""
    if component.owned_by_id is None:
        return []
    if component.owned_by_id == component.id:
        return [
            _issue(
                codes.ERROR_INVALID_PARENT,
                "a component cannot own itself",
                f"/ops/{index}/component/ownedById",
            )
        ]
    owner = final_components.get(component.owned_by_id)
    if owner is None:
        return [
            _issue(
                codes.ERROR_INVALID_PARENT,
                "owner must be a live component of this architecture",
                f"/ops/{index}/component/ownedById",
            )
        ]
    owner_kind = kinds.get(owner.resource_type_key)
    if owner_kind is None:
        return []
    if component.resource_type_key not in owner_kind.companions:
        declared = ", ".join(owner_kind.companions) or "none"
        return [
            _issue(
                codes.ERROR_INVALID_PARENT,
                f"{component.resource_type_key} is not a companion of {owner.resource_type_key}; "
                f"companions: {declared}",
                f"/ops/{index}/component/ownedById",
                target_id=owner.id,
            )
        ]
    return []


# --- edges ------------------------------------------------------------------------------------


def _edge_issues(
    plan: Plan,
    kinds: Mapping[str, KindSnapshot],
    final_components: Mapping[UUID, Component],
    final_connections: Mapping[UUID, Connection],
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    duplicate_counts: Counter[tuple[UUID, UUID, str]] = Counter(
        (connection.from_component_id, connection.to_component_id, connection.intent.value)
        for connection in final_connections.values()
    )

    for subject_id, connection in plan.connections.items():
        index = plan.origin_index(GraphSubject.CONNECTION, subject_id)
        if connection.lifecycle == Lifecycle.DELETED:
            continue
        source = final_components.get(connection.from_component_id)
        target = final_components.get(connection.to_component_id)
        if source is None or target is None:
            issues.append(
                _issue(
                    codes.ERROR_INVALID_EDGE,
                    "both endpoints must be live components of this architecture",
                    f"/ops/{index}/edge",
                )
            )
            continue
        if source.id == target.id:
            issues.append(
                _issue(
                    codes.ERROR_INVALID_EDGE,
                    "a component cannot be connected to itself",
                    f"/ops/{index}/edge",
                )
            )
            continue
        key = (connection.from_component_id, connection.to_component_id, connection.intent.value)
        if duplicate_counts[key] > 1:
            issues.append(
                _issue(
                    codes.ERROR_INVALID_EDGE,
                    f"duplicate {connection.intent.value} edge between these two components",
                    f"/ops/{index}/edge",
                    target_id=connection.id,
                )
            )
        kind = kinds.get(source.resource_type_key)
        if kind is None:
            continue
        rules = kind.outbound_to(target.resource_type_key)
        if not rules:
            issues.append(
                _issue(
                    codes.ERROR_INVALID_EDGE,
                    f"{source.resource_type_key} cannot connect to {target.resource_type_key}",
                    f"/ops/{index}/edge/intent",
                    target_id=connection.id,
                )
            )
            continue
        allowed_intents = {intent for rule in rules for intent in rule.intents}
        if connection.intent.value not in allowed_intents:
            issues.append(
                _issue(
                    codes.ERROR_INVALID_EDGE,
                    f"intent {connection.intent.value!r} is not allowed from "
                    f"{source.resource_type_key} to {target.resource_type_key}; "
                    f"allowed: {', '.join(sorted(allowed_intents))}",
                    f"/ops/{index}/edge/intent",
                    target_id=connection.id,
                )
            )
        allowed_actions = {action for rule in rules for action in rule.actions}
        for action in connection.actions:
            if action not in allowed_actions:
                issues.append(
                    _issue(
                        codes.ERROR_INVALID_EDGE,
                        f"action {action!r} is not allowed on this edge",
                        f"/ops/{index}/edge/actions",
                        target_id=connection.id,
                    )
                )
    return issues


# --- helpers ----------------------------------------------------------------------------------


def _final_components(plan: Plan, live: LiveGraph) -> dict[UUID, Component]:
    final = {
        subject_id: component
        for subject_id, component in live.components.items()
        if component.lifecycle != Lifecycle.DELETED
    }
    final.update(plan.components)
    return {
        subject_id: component
        for subject_id, component in final.items()
        if component.lifecycle != Lifecycle.DELETED
    }


def _final_connections(plan: Plan, live: LiveGraph) -> dict[UUID, Connection]:
    final = {
        subject_id: connection
        for subject_id, connection in live.connections.items()
        if connection.lifecycle != Lifecycle.DELETED
    }
    final.update(plan.connections)
    return {
        subject_id: connection
        for subject_id, connection in final.items()
        if connection.lifecycle != Lifecycle.DELETED
    }


def _issue(
    code: str,
    message: str,
    path: str,
    *,
    severity: Severity = Severity.HIGH,
    blocking: bool = True,
    target_id: UUID | None = None,
) -> ValidationIssue:
    return ValidationIssue(
        code=code,
        message=message,
        severity=severity,
        blocking=blocking,
        path=path,
        target_id=target_id,
    )

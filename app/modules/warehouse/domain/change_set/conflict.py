"""Field-authority conflict detection (08 §7.2, decision WH14).

The rule is narrow on purpose: only a ``terraform`` writer (an import) colliding with a path whose
current writer is ``user`` is a conflict. Two people editing the same field are handled by the
revision guard (409 stale), and a person overwriting an import is exactly what the human is for.

Nothing here applies or persists: the caller writes the conflict rows and marks the change set
``conflicted``, then returns both sides to the client.
"""

from datetime import timedelta
from uuid import UUID

from app.modules.warehouse.domain.change_set.ops import ChangeOp, ComponentUpdate, EdgeUpdate
from app.modules.warehouse.domain.change_set.pipeline import Plan, component_value
from app.modules.warehouse.domain.entities import Conflict, ProvenanceRecord
from app.modules.warehouse.domain.provenance import is_protected
from app.modules.warehouse.domain.repositories import LiveGraph
from app.modules.warehouse.domain.value_objects import (
    ChangeSource,
    ConflictSide,
    ConflictStatus,
    ConflictType,
    GraphSubject,
)
from app.shared.clock import utcnow
from app.shared.vocabulary import Authority

#: Unresolved conflicts expire to ``superseded`` after 14 days (08 §7.2 rule 6).
CONFLICT_TTL = timedelta(days=14)


def detect(
    plan: Plan,
    ops: list[ChangeOp],
    provenance: list[ProvenanceRecord],
    live: LiveGraph,
    *,
    org_id: UUID,
    architecture_id: UUID,
    change_set_id: UUID,
    incoming_authority: Authority,
    source: ChangeSource,
    revision: int,
) -> list[Conflict]:
    """One conflict per touched path whose current authority is protected."""
    if incoming_authority != Authority.TERRAFORM:
        return []
    known = {(row.subject_type, row.subject_id, row.path): row for row in provenance}
    now = utcnow()
    conflicts: list[Conflict] = []
    seen: set[tuple[GraphSubject, UUID, str]] = set()

    for touched in plan.touched_paths:
        key = (touched.subject, touched.subject_id, touched.path)
        if key in seen:
            continue
        seen.add(key)
        current = known.get(key)
        if current is None or not is_protected(current.authority):
            continue
        conflicts.append(
            Conflict(
                org_id=org_id,
                architecture_id=architecture_id,
                change_set_id=change_set_id,
                subject_type=touched.subject,
                subject_id=touched.subject_id,
                path=touched.path,
                conflict_type=ConflictType.FIELD_AUTHORITY,
                ours=ConflictSide(
                    value=_current_value(touched.subject, touched.subject_id, touched.path, live),
                    authority=current.authority,
                    source=current.source,
                    ref=current.ref,
                    at=current.recorded_at,
                    revision=current.revision,
                ),
                theirs=ConflictSide(
                    value=_incoming_value(ops, touched.op_index),
                    authority=incoming_authority,
                    source=source.component,
                    ref=source.ref,
                    at=now,
                    revision=revision,
                ),
                status=ConflictStatus.OPEN,
                expires_at=now + CONFLICT_TTL,
            )
        )
    return conflicts


def _current_value(subject: GraphSubject, subject_id: UUID, path: str, live: LiveGraph) -> object:
    if subject == GraphSubject.COMPONENT:
        component = live.components.get(subject_id)
        return component_value(component, path) if component is not None else None
    connection = live.connections.get(subject_id)
    if connection is None:
        return None
    return connection.model_dump(by_alias=True, mode="json")


def _incoming_value(ops: list[ChangeOp], index: int) -> object:
    if index >= len(ops):
        return None
    op = ops[index]
    if isinstance(op, ComponentUpdate | EdgeUpdate):
        return op.value
    return None

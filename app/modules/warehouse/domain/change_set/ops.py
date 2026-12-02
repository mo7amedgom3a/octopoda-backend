"""Change-set operations (08 §4.2): the only vocabulary for mutating the graph.

Stored as JSONB in ``warehouse.change_sets.ops`` and ``warehouse.revisions.ops`` with camelCase
keys, discriminated by ``op``. Layout ops are accepted by the ``layout`` module only; the
warehouse pipeline rejects them (I6).
"""

from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field

from app.modules.warehouse.domain.value_objects import (
    ComponentDraft,
    ConnectionDraft,
    DecisionRecord,
    Resolution,
)
from app.shared.entity import Document


class ComponentAdd(Document):
    op: Literal["component.add"] = "component.add"
    component: ComponentDraft


class ComponentUpdate(Document):
    op: Literal["component.update"] = "component.update"
    target_id: UUID
    path: str  # JSON Pointer, e.g. '/config/overrides/multi_az'
    value: Any = None
    previous: Any = None  # optional optimistic field check
    unset: bool = False


class ComponentReparent(Document):
    op: Literal["component.reparent"] = "component.reparent"
    target_id: UUID
    # A real id or the ``tempId`` of a component added in the same change set (reparents apply
    # after adds), e.g. moving a function into a subnet declared in the same `.octo` edit.
    parent_id: UUID | str | None


class ComponentRetype(Document):
    """Change a component's catalog kind, keeping its id, handle, overrides and edges. Used to
    classify an imported ``generic`` component (A7). ``previous`` is an optimistic check."""

    op: Literal["component.retype"] = "component.retype"
    target_id: UUID
    kind: str = Field(min_length=1, max_length=128)
    previous: str | None = None


class ComponentRemove(Document):
    op: Literal["component.remove"] = "component.remove"
    target_id: UUID
    cascade: Literal["edges"] = "edges"


class EdgeAdd(Document):
    op: Literal["edge.add"] = "edge.add"
    edge: ConnectionDraft


class EdgeUpdate(Document):
    op: Literal["edge.update"] = "edge.update"
    target_id: UUID
    path: str
    value: Any = None
    unset: bool = False


class EdgeRemove(Document):
    op: Literal["edge.remove"] = "edge.remove"
    target_id: UUID


class LayoutUpdate(Document):
    op: Literal["layout.update"] = "layout.update"
    view_id: str
    target_id: UUID
    patch: dict[str, Any]


class EvidenceAttach(Document):
    op: Literal["evidence.attach"] = "evidence.attach"
    evidence_id: UUID


class VersionCreate(Document):
    op: Literal["version.create"] = "version.create"
    label: str | None = None
    decision_record: DecisionRecord | None = None


class ProposalResolve(Document):
    op: Literal["proposal.resolve"] = "proposal.resolve"
    change_set_id: UUID
    resolution: Resolution
    patch: dict[str, Any] | None = None


ChangeOp = Annotated[
    ComponentAdd
    | ComponentUpdate
    | ComponentReparent
    | ComponentRetype
    | ComponentRemove
    | EdgeAdd
    | EdgeUpdate
    | EdgeRemove
    | LayoutUpdate
    | EvidenceAttach
    | VersionCreate
    | ProposalResolve,
    Field(discriminator="op"),
]

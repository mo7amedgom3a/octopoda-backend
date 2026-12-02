"""Pydantic request/response schemas (API contract, exported to OpenAPI).

camelCase at the edge, snake_case inside. Input models **forbid** unknown fields, so a typo is a 422
instead of a silent no-op.

The ops arrive with **strings**, because a client addresses a component by public id (``cmp_…``)
while the domain op union stores a ``UUID``. ``to_domain()`` is the single place that decodes
prefixes and leaves anything that is not a ``cmp_``/``edg_`` id alone: those are ``tempId`` values,
which the planner resolves (WH5, D8). ``origin`` is not accepted in the body — it is derived.
"""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.core.errors import OctopodaError
from app.core.ids import IdPrefix, decode, encode
from app.modules.warehouse.domain.change_set import codes
from app.modules.warehouse.domain.change_set.envelope import MAX_OPS, ChangeSetRequest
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
    EvidenceAttach,
    LayoutUpdate,
    ProposalResolve,
    VersionCreate,
)
from app.modules.warehouse.domain.value_objects import (
    ChangeOrigin,
    ChangeSetStatus,
    ChangeSource,
    ComponentDraft,
    ConnectionDraft,
    Lifecycle,
    Ownership,
    ProposalStatus,
    Resolution,
    SourceRef,
    ValidationIssue,
    ValidationResult,
)
from app.shared.vocabulary import Intent, Severity

MAX_HANDLE = 128
MAX_TITLE = 200
MAX_RATIONALE = 4000
MAX_REASON = 2000

#: Sources a public route may claim. ``terraform-import``/``restore``/``fix`` are server-derived.
PublicSource = Literal["dsl", "canvas", "agent", "mcp", "cli"]

_ORIGIN_BY_SOURCE: dict[str, ChangeOrigin] = {
    "dsl": ChangeOrigin.DSL,
    "canvas": ChangeOrigin.CANVAS,
    "agent": ChangeOrigin.AGENT,
    "mcp": ChangeOrigin.MCP,
    "cli": ChangeOrigin.CI,
}


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class ApiInput(ApiModel):
    """Request body: unknown keys are a client bug, not something to ignore."""

    model_config = ConfigDict(extra="forbid")


# --- inputs ------------------------------------------------------------------------------------


class SourceIn(ApiInput):
    """Which adapter produced the change set. ``component`` decides the authority (WH5)."""

    component: PublicSource
    version: str | None = Field(default=None, max_length=64)
    ref: str | None = Field(default=None, max_length=256)


class ComponentDraftIn(ApiInput):
    temp_id: str | None = Field(default=None, min_length=1, max_length=64)
    handle: str = Field(min_length=1, max_length=MAX_HANDLE)
    name: str | None = Field(default=None, max_length=200)
    kind: str = Field(min_length=1, max_length=128)
    canonical_kind: str | None = Field(default=None, max_length=64)
    parent_id: str | None = Field(default=None, max_length=64)
    owned_by_id: str | None = Field(default=None, max_length=64)
    overrides: dict[str, Any] = Field(default_factory=dict)
    tags: dict[str, str] = Field(default_factory=dict)
    ownership: Ownership | None = None
    source_refs: list[SourceRef] = Field(default_factory=list)
    extensions: dict[str, Any] = Field(default_factory=dict)


class ComponentAddIn(ApiInput):
    op: Literal["component.add"] = "component.add"
    component: ComponentDraftIn


class ComponentUpdateIn(ApiInput):
    op: Literal["component.update"] = "component.update"
    target_id: str
    path: str = Field(min_length=1, max_length=512)
    value: Any = None
    previous: Any = None
    unset: bool = False


class ComponentReparentIn(ApiInput):
    op: Literal["component.reparent"] = "component.reparent"
    target_id: str
    parent_id: str | None = Field(default=None, max_length=64)


class ComponentRetypeIn(ApiInput):
    op: Literal["component.retype"] = "component.retype"
    target_id: str
    kind: str = Field(min_length=1, max_length=128)
    previous: str | None = Field(default=None, max_length=128)


class ComponentRemoveIn(ApiInput):
    op: Literal["component.remove"] = "component.remove"
    target_id: str
    cascade: Literal["edges"] = "edges"


class EdgeDraftIn(ApiInput):
    temp_id: str | None = Field(default=None, min_length=1, max_length=64)
    from_id: str = Field(max_length=64)
    to_id: str = Field(max_length=64)
    intent: Intent
    protocol: str | None = Field(default=None, max_length=32)
    port: int | None = Field(default=None, ge=0, le=65535)
    actions: list[str] = Field(default_factory=list)
    config: dict[str, Any] = Field(default_factory=dict)


class EdgeAddIn(ApiInput):
    op: Literal["edge.add"] = "edge.add"
    edge: EdgeDraftIn


class EdgeUpdateIn(ApiInput):
    op: Literal["edge.update"] = "edge.update"
    target_id: str
    path: str = Field(min_length=1, max_length=512)
    value: Any = None
    unset: bool = False


class EdgeRemoveIn(ApiInput):
    op: Literal["edge.remove"] = "edge.remove"
    target_id: str


#: Ops the warehouse does **not** apply (layout owns presentation, evidence is append-only,
#: versions land in P3, conflicts are resolved by an endpoint). They are accepted by the schema so
#: the pipeline can answer 400 with a message naming the owner instead of a bare 422.
class LayoutUpdateIn(ApiInput):
    op: Literal["layout.update"] = "layout.update"
    view_id: str = Field(min_length=1, max_length=64)
    target_id: str
    patch: dict[str, Any] = Field(default_factory=dict)


class VersionCreateIn(ApiInput):
    op: Literal["version.create"] = "version.create"
    label: str | None = Field(default=None, max_length=200)


class EvidenceAttachIn(ApiInput):
    op: Literal["evidence.attach"] = "evidence.attach"
    evidence_id: str = Field(min_length=1, max_length=64)


class ProposalResolveIn(ApiInput):
    op: Literal["proposal.resolve"] = "proposal.resolve"
    change_set_id: str = Field(min_length=1, max_length=64)
    resolution: Resolution


OpIn = Annotated[
    ComponentAddIn
    | ComponentUpdateIn
    | ComponentReparentIn
    | ComponentRetypeIn
    | ComponentRemoveIn
    | EdgeAddIn
    | EdgeUpdateIn
    | EdgeRemoveIn
    | LayoutUpdateIn
    | VersionCreateIn
    | EvidenceAttachIn
    | ProposalResolveIn,
    Field(discriminator="op"),
]


class ChangeSetIn(ApiInput):
    base_revision: int = Field(ge=0)
    source: SourceIn
    ops: list[OpIn] = Field(min_length=1, max_length=MAX_OPS)

    def to_domain(self) -> ChangeSetRequest:
        return ChangeSetRequest(
            base_revision=self.base_revision,
            source=ChangeSource(
                component=self.source.component,
                version=self.source.version,
                ref=self.source.ref,
            ),
            ops=[_op_to_domain(op) for op in self.ops],
            origin=_ORIGIN_BY_SOURCE[self.source.component],
        )


class ProposalIn(ApiInput):
    base_revision: int = Field(ge=0)
    source: SourceIn
    title: str = Field(min_length=1, max_length=MAX_TITLE)
    rationale: str | None = Field(default=None, max_length=MAX_RATIONALE)
    ops: list[OpIn] = Field(min_length=1, max_length=MAX_OPS)

    def to_request(self) -> ChangeSetRequest:
        return ChangeSetIn(base_revision=self.base_revision, source=self.source, ops=self.ops).to_domain()


class ResolveIn(ApiInput):
    resolution: Resolution
    reason: str | None = Field(default=None, max_length=MAX_REASON)


class RejectIn(ApiInput):
    reason: str = Field(min_length=1, max_length=MAX_REASON)


# --- outputs -----------------------------------------------------------------------------------


class ValidationIssueOut(ApiModel):
    code: str
    message: str
    severity: Severity
    blocking: bool
    path: str | None = None
    target_id: str | None = None
    fix: dict[str, Any] | None = None


class ValidationOut(ApiModel):
    ok: bool
    issues: list[ValidationIssueOut]
    checked_at: datetime | None = None


class ActorOut(ApiModel):
    type: str
    id: str
    name: str | None = None
    client: str | None = None


class SourceOut(ApiModel):
    component: str
    version: str | None = None
    ref: str | None = None


class ChangeSetOut(ApiModel):
    id: str
    org_id: str
    project_id: str
    architecture_id: str
    base_revision: int
    applied_revision: int | None = None
    origin: ChangeOrigin
    actor: ActorOut
    source: SourceOut
    ops: list[dict[str, Any]]
    status: ChangeSetStatus
    validation: ValidationOut | None = None
    conflict_paths: list[str]
    rejection_reason: str | None = None
    superseded_by: str | None = None
    created_at: datetime
    validated_at: datetime | None = None
    applied_at: datetime | None = None


class ConflictSideOut(ApiModel):
    value: Any = None
    authority: str
    source: str | None = None
    ref: str | None = None
    at: datetime | None = None
    revision: int | None = None


class ConflictOut(ApiModel):
    id: str
    change_set_id: str
    subject_type: str
    subject_id: str
    path: str
    conflict_type: str
    ours: ConflictSideOut
    theirs: ConflictSideOut
    status: str
    resolution: str | None = None
    resolution_change_set_id: str | None = None
    expires_at: datetime | None = None


class ApplyResultOut(ApiModel):
    change_set: ChangeSetOut
    revision: int | None = None
    id_map: dict[str, str]


class ValidationReportOut(ApiModel):
    ok: bool
    issues: list[ValidationIssueOut]
    current_revision: int


class ComponentOut(ApiModel):
    id: str
    handle: str
    name: str
    kind: str
    canonical_kind: str | None = None
    category: str | None = None
    parent_id: str | None = None
    owned_by_id: str | None = None
    overrides: dict[str, Any]
    tags: dict[str, str]
    ownership: dict[str, Any] | None = None
    source_refs: list[dict[str, Any]]
    lifecycle: Lifecycle
    revision: str | None = None
    created_revision: int
    updated_revision: int
    created_at: datetime
    updated_at: datetime


class EdgeOut(ApiModel):
    id: str
    from_id: str
    to_id: str
    intent: Intent
    protocol: str | None = None
    port: int | None = None
    actions: list[str]
    config: dict[str, Any]
    lifecycle: Lifecycle
    revision: str | None = None
    created_revision: int
    updated_revision: int


class ProvenanceOut(ApiModel):
    path: str
    authority: str
    source: str
    ref: str | None = None
    change_set_id: str
    revision: int
    actor: ActorOut
    recorded_at: datetime


class ComponentRecordOut(ComponentOut):
    provenance: list[ProvenanceOut]


class GraphOut(ApiModel):
    architecture_id: str
    revision: int
    components: list[ComponentOut]
    connections: list[EdgeOut]


class ResolveOut(ApiModel):
    resolution: Resolution
    conflicts: list[ConflictOut]
    change_set_id: str | None = None
    revision: int | None = None


class ProposalDiffOut(ApiModel):
    added: list[str]
    changed: list[str]
    removed: list[str]
    renamed: dict[str, str]


class ProposalImpactOut(ApiModel):
    blast_radius: list[str]
    cost_delta_cents: int | None = None
    findings_delta: int | None = None
    notes: list[str]


class ProposalOut(ApiModel):
    id: str
    architecture_id: str
    change_set_id: str
    title: str
    rationale: str | None = None
    created_by: ActorOut
    client: str | None = None
    status: ProposalStatus
    diff: ProposalDiffOut
    impact: ProposalImpactOut
    decided_by: str | None = None
    decided_at: datetime | None = None
    decision_reason: str | None = None
    expires_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ProposalPageOut(ApiModel):
    data: list[ProposalOut]
    next_cursor: str | None = None


class ProposalCreatedOut(ApiModel):
    proposal: ProposalOut
    change_set: ChangeSetOut


class ProposalDecisionOut(ApiModel):
    proposal: ProposalOut
    change_set: ChangeSetOut
    revision: int | None = None


# --- domain mapping ----------------------------------------------------------------------------


def _op_to_domain(op: OpIn) -> ChangeOp:  # noqa: PLR0911 - one branch per op type, by design
    if isinstance(op, ComponentAddIn):
        draft = op.component
        return ComponentAdd(
            component=ComponentDraft(
                temp_id=draft.temp_id,
                handle=draft.handle,
                name=draft.name,
                kind=draft.kind,
                canonical_kind=draft.canonical_kind,
                parent_id=_component_ref(draft.parent_id),
                owned_by_id=_component_ref(draft.owned_by_id),
                overrides=draft.overrides,
                tags=draft.tags,
                ownership=draft.ownership,
                source_refs=draft.source_refs,
                extensions=draft.extensions,
            )
        )
    if isinstance(op, ComponentUpdateIn):
        return ComponentUpdate(
            target_id=_target(op.target_id, IdPrefix.COMPONENT),
            path=op.path,
            value=op.value,
            previous=op.previous,
            unset=op.unset,
        )
    if isinstance(op, ComponentReparentIn):
        return ComponentReparent(
            target_id=_target(op.target_id, IdPrefix.COMPONENT),
            parent_id=_component_ref(op.parent_id),
        )
    if isinstance(op, ComponentRetypeIn):
        return ComponentRetype(
            target_id=_target(op.target_id, IdPrefix.COMPONENT), kind=op.kind, previous=op.previous
        )
    if isinstance(op, ComponentRemoveIn):
        return ComponentRemove(target_id=_target(op.target_id, IdPrefix.COMPONENT), cascade=op.cascade)
    if isinstance(op, EdgeAddIn):
        edge_draft = op.edge
        return EdgeAdd(
            edge=ConnectionDraft(
                temp_id=edge_draft.temp_id,
                from_id=_required_component_ref(edge_draft.from_id, "fromId"),
                to_id=_required_component_ref(edge_draft.to_id, "toId"),
                intent=edge_draft.intent,
                protocol=edge_draft.protocol,
                port=edge_draft.port,
                actions=edge_draft.actions,
                config=edge_draft.config,
            )
        )
    if isinstance(op, EdgeUpdateIn):
        return EdgeUpdate(
            target_id=_target(op.target_id, IdPrefix.EDGE),
            path=op.path,
            value=op.value,
            unset=op.unset,
        )
    if isinstance(op, LayoutUpdateIn):
        return LayoutUpdate(
            view_id=op.view_id,
            target_id=_target(op.target_id, IdPrefix.COMPONENT),
            patch=op.patch,
        )
    if isinstance(op, VersionCreateIn):
        return VersionCreate(label=op.label)
    if isinstance(op, EvidenceAttachIn):
        return EvidenceAttach(evidence_id=_target(op.evidence_id, IdPrefix.EVIDENCE))
    if isinstance(op, ProposalResolveIn):
        return ProposalResolve(
            change_set_id=_target(op.change_set_id, IdPrefix.CHANGE_SET),
            resolution=op.resolution,
        )
    return EdgeRemove(target_id=_target(op.target_id, IdPrefix.EDGE))


def _component_ref(value: str | None) -> UUID | str | None:
    """A real id (``cmp_…`` or a UUID) or a ``tempId`` — the planner distinguishes them."""
    if value is None:
        return None
    try:
        return UUID(value)
    except ValueError:
        pass
    if value.startswith(f"{IdPrefix.COMPONENT.value}_"):
        return _decode(value, IdPrefix.COMPONENT)
    return value


def _required_component_ref(value: str, field: str) -> UUID | str:
    resolved = _component_ref(value)
    if resolved is None:
        raise _schema_error(f"{field} is required")
    return resolved


def _target(value: str, prefix: IdPrefix) -> UUID:
    return _decode(value, prefix)


def _decode(value: str, prefix: IdPrefix) -> UUID:
    try:
        return decode(value, prefix)
    except ValueError as exc:
        raise _schema_error(f"{value!r} is not a {prefix.value}_ id") from exc


def _schema_error(message: str) -> OctopodaError:
    return OctopodaError(message, code=codes.ERROR_SCHEMA, status_code=422)


def issue_out(issue: ValidationIssue) -> ValidationIssueOut:
    target = issue.target_id
    return ValidationIssueOut(
        code=issue.code,
        message=issue.message,
        severity=issue.severity,
        blocking=issue.blocking,
        path=issue.path,
        target_id=encode_target(target),
        fix=issue.fix,
    )


def encode_target(target: UUID | str | None) -> str | None:
    if target is None or isinstance(target, str):
        return target
    return encode(IdPrefix.COMPONENT, target)


def validation_out(validation: ValidationResult | None) -> ValidationOut | None:
    if validation is None:
        return None
    return ValidationOut(
        ok=validation.ok,
        issues=[issue_out(issue) for issue in validation.issues],
        checked_at=validation.checked_at,
    )


__all__ = [
    "ApplyResultOut",
    "ChangeSetIn",
    "ChangeSetOut",
    "ComponentOut",
    "ComponentRecordOut",
    "ConflictOut",
    "ConflictSideOut",
    "EdgeOut",
    "GraphOut",
    "ProposalCreatedOut",
    "ProposalDecisionOut",
    "ProposalDiffOut",
    "ProposalImpactOut",
    "ProposalIn",
    "ProposalOut",
    "ProposalPageOut",
    "ProvenanceOut",
    "RejectIn",
    "ResolveIn",
    "ResolveOut",
    "SourceIn",
    "ValidationIssueOut",
    "ValidationReportOut",
    "encode_target",
    "issue_out",
    "validation_out",
]

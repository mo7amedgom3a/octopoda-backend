"""Warehouse entities: the canonical graph head, content-addressed revisions, provenance, the
change log, change sets, proposals and conflicts (08 §3-§7).

Storage model (hybrid):
- ``GraphHead`` + ``Component`` + ``Connection`` are the live head that change sets mutate.
- ``ComponentRevision`` / ``ConnectionRevision`` are immutable, content-addressed documents;
  ``versions.manifest`` points at them, so unchanged components are shared across versions.
- ``RevisionEntry`` is the append-only change log, one row per applied graph revision.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import Field

from app.modules.warehouse.domain.change_set.ops import ChangeOp
from app.modules.warehouse.domain.value_objects import (
    ChangeOrigin,
    ChangeSetStatus,
    ChangeSource,
    ConflictSide,
    ConflictStatus,
    ConflictType,
    GraphSubject,
    Lifecycle,
    Ownership,
    ProposalDiff,
    ProposalImpact,
    ProposalStatus,
    Requirement,
    Resolution,
    SourceRef,
    ValidationResult,
    Variable,
)
from app.shared.clock import utcnow
from app.shared.entity import Entity, Record
from app.shared.vocabulary import ActorRef, ActorType, Authority, Intent


class GraphHead(Record):
    """One row per architecture: the head revision counter (optimistic concurrency, I4)."""

    architecture_id: UUID
    org_id: UUID
    revision: int = 0
    graph_hash: str | None = None
    requirements: list[Requirement] = []
    variables: dict[str, Variable] = {}
    last_change_set_id: UUID | None = None
    updated_at: datetime = Field(default_factory=utcnow)


class Component(Entity):
    """The atomic warehouse record (08 §3.2). Effective config is computed, never stored:
    catalog defaults ⊕ overrides ⊕ injected."""

    org_id: UUID
    architecture_id: UUID
    handle: str  # unique per architecture among live components; rename keeps id
    name: str
    canonical_kind_id: str | None = None  # 'serverless_function' (null for generic)
    resource_type_key: str  # 'aws_lambda_function' | 'generic'
    resource_type_id: UUID | None = None
    schema_version_id: UUID | None = None
    kind_version: int = 1
    category: str | None = None
    parent_id: UUID | None = None
    owned_by_id: UUID | None = None  # companion owner (e.g. role owned by a Lambda)
    overrides: dict[str, Any] = {}
    injected: dict[str, Any] = {}
    tags: dict[str, str] = {}
    ownership: Ownership | None = None
    source_refs: list[SourceRef] = []
    extensions: dict[str, Any] = {}  # unknown imported fields, preserved (I10)
    lifecycle: Lifecycle = Lifecycle.ACTIVE
    current_revision_id: UUID | None = None
    created_revision: int
    updated_revision: int
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    deleted_at: datetime | None = None


class Connection(Entity):
    """A directed intent between two components (08 §3.3)."""

    org_id: UUID
    architecture_id: UUID
    from_component_id: UUID
    to_component_id: UUID
    intent: Intent
    protocol: str | None = None
    port: int | None = None
    actions: list[str] = []
    config: dict[str, Any] = {}
    generates: list[str] = []  # ids of companions/statements this edge compiles into
    lifecycle: Lifecycle = Lifecycle.ACTIVE
    current_revision_id: UUID | None = None
    created_revision: int
    updated_revision: int
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    deleted_at: datetime | None = None


class ComponentRevision(Entity):
    """Immutable canonical document of a component at a point in time (content-addressed)."""

    org_id: UUID
    architecture_id: UUID
    subject_id: UUID  # component id
    content_hash: bytes  # sha256 of the canonical document
    document: dict[str, Any]
    schema_version: str
    created_at: datetime = Field(default_factory=utcnow)


class ConnectionRevision(Entity):
    org_id: UUID
    architecture_id: UUID
    subject_id: UUID  # connection id
    content_hash: bytes
    document: dict[str, Any]
    schema_version: str
    created_at: datetime = Field(default_factory=utcnow)


class ProvenanceRecord(Entity):
    """Current writer of one path of one subject (08 §3.7). History lives in the change log."""

    org_id: UUID
    architecture_id: UUID
    subject_type: GraphSubject
    subject_id: UUID
    path: str  # JSON Pointer
    authority: Authority
    source: str  # 'dsl' | 'plan.json' | 'canvas' | ...
    ref: str | None = None  # 'orders.octo:14' | 'aws_db_instance.orders_db'
    change_set_id: UUID
    revision: int
    actor: ActorRef
    recorded_at: datetime = Field(default_factory=utcnow)


class RevisionEntry(Record):
    """Append-only change log: what was applied at each graph revision (replayable)."""

    architecture_id: UUID
    revision: int
    org_id: UUID
    change_set_id: UUID
    ops: list[ChangeOp]
    changed_component_ids: list[UUID] = []
    changed_connection_ids: list[UUID] = []
    actor: ActorRef
    source: ChangeSource
    graph_hash: str | None = None
    applied_at: datetime = Field(default_factory=utcnow)


class ChangeSet(Entity):
    """The only way to mutate the graph (08 §4)."""

    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    base_revision: int
    applied_revision: int | None = None
    origin: ChangeOrigin
    actor_type: ActorType
    actor_id: str
    actor: ActorRef
    source: ChangeSource
    idempotency_key: str
    ops: list[ChangeOp]
    status: ChangeSetStatus = ChangeSetStatus.PROPOSED
    approval_required: bool = False
    approved_by: UUID | None = None
    approved_at: datetime | None = None
    rebaseable: bool = False
    auto_apply: bool = False
    validation: ValidationResult | None = None
    conflict_paths: list[str] = []
    rejection_reason: str | None = None
    superseded_by: UUID | None = None
    created_at: datetime = Field(default_factory=utcnow)
    validated_at: datetime | None = None
    applied_at: datetime | None = None


class Proposal(Entity):
    """A change set awaiting a human (or policy) decision. Agents can only create these."""

    org_id: UUID
    architecture_id: UUID
    change_set_id: UUID
    title: str
    rationale: str | None = None
    created_by: ActorRef
    client: str | None = None  # 'claude-code', 'cursor', 'studio'
    status: ProposalStatus = ProposalStatus.OPEN
    diff: ProposalDiff = Field(default_factory=ProposalDiff)
    impact: ProposalImpact = Field(default_factory=ProposalImpact)
    estimate_delta_cents: int | None = None
    findings_delta: int | None = None
    decided_by: UUID | None = None
    decided_at: datetime | None = None
    decision_reason: str | None = None
    expires_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Conflict(Entity):
    """A proposal touching a path owned by a stronger authority (08 §7)."""

    org_id: UUID
    architecture_id: UUID
    change_set_id: UUID
    subject_type: GraphSubject
    subject_id: UUID
    path: str
    conflict_type: ConflictType
    ours: ConflictSide
    theirs: ConflictSide
    status: ConflictStatus = ConflictStatus.OPEN
    resolution: Resolution | None = None
    resolved_by: UUID | None = None
    resolved_at: datetime | None = None
    resolution_change_set_id: UUID | None = None
    expires_at: datetime | None = None  # default 14 days → superseded
    created_at: datetime = Field(default_factory=utcnow)

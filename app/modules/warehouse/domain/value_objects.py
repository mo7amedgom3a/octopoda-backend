"""Warehouse value objects: lifecycle/status enums and the JSONB documents of the graph."""

from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from app.shared.entity import Document
from app.shared.vocabulary import Authority, Intent, Severity


class Lifecycle(StrEnum):
    PROPOSED = "proposed"
    ACTIVE = "active"
    DEPRECATED = "deprecated"
    DELETED = "deleted"


class ChangeOrigin(StrEnum):
    DSL = "dsl"
    CANVAS = "canvas"
    IMPORT = "import"
    AGENT = "agent"
    MCP = "mcp"
    TEMPLATE = "template"
    RESTORE = "restore"
    FIX = "fix"
    CI = "ci"
    COST = "cost"  # a cost scenario's "Apply" (config levers → proposal)


class ChangeSetStatus(StrEnum):
    """08 §4.1: proposed → validated → (approved) → applied | rejected | conflicted | superseded."""

    PROPOSED = "proposed"
    VALIDATED = "validated"
    APPROVED = "approved"
    APPLIED = "applied"
    REJECTED = "rejected"
    CONFLICTED = "conflicted"
    SUPERSEDED = "superseded"


class ProposalStatus(StrEnum):
    OPEN = "open"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"
    EXPIRED = "expired"


class ConflictType(StrEnum):
    FIELD_AUTHORITY = "field_authority"
    CONCURRENT_EDIT = "concurrent_edit"
    STRUCTURAL = "structural"
    STALE_IMPORT = "stale_import"


class ConflictStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"
    SUPERSEDED = "superseded"


class Resolution(StrEnum):
    MINE = "mine"
    THEIRS = "theirs"
    MERGE = "merge"


class GraphSubject(StrEnum):
    COMPONENT = "component"
    CONNECTION = "connection"


class ManagedBy(StrEnum):
    OCTOPODA = "octopoda"
    USER = "user"
    OBSERVED = "observed"


# --- documents stored on components / connections -------------------------------------------


class SourceRef(Document):
    """Where a component is defined in code (08 §3.2 sourceRefs)."""

    type: str  # 'terraform' | 'cloudformation' | 'observed' | 'octo'
    address: str | None = None  # 'module.orders.aws_lambda_function.processor'
    file: str | None = None
    line: int | None = None
    module: str | None = None
    managed_by: ManagedBy | None = None


class Ownership(Document):
    team: str | None = None
    owner: str | None = None
    cost_center: str | None = None


class ChangeSource(Document):
    """Which adapter produced a change set: component name, its version, and a ref."""

    component: str  # 'dsl' | 'canvas' | 'terraform-import' | 'mcp' ...
    version: str | None = None
    ref: str | None = None  # 'orders.octo:14'


class ComponentDraft(Document):
    """Payload of ``component.add``. The server assigns ``id`` when absent."""

    id: UUID | None = None
    temp_id: str | None = None
    handle: str
    name: str | None = None
    kind: str  # resource type key, e.g. 'aws_lambda_function' (D1)
    canonical_kind: str | None = None
    parent_id: UUID | str | None = None  # a real id or a temp id within the change set
    #: The component that owns this one as a companion (08 §3.2: Lambda → its role, log group, …).
    #: A real id or a temp id within the change set; the owner's catalog kind must list this kind.
    owned_by_id: UUID | str | None = None
    overrides: dict[str, Any] = {}
    tags: dict[str, str] = {}
    ownership: Ownership | None = None
    source_refs: list[SourceRef] = []
    #: Provider-specific data kept verbatim (an import's unknown fields, I10). Never validated
    #: against the kind schema; the exporter decides whether it can render them.
    extensions: dict[str, Any] = {}


class ConnectionDraft(Document):
    """Payload of ``edge.add``."""

    id: UUID | None = None
    temp_id: str | None = None
    from_id: UUID | str
    to_id: UUID | str
    intent: Intent
    protocol: str | None = None
    port: int | None = None
    actions: list[str] = []
    config: dict[str, Any] = {}


class Requirement(Document):
    id: str  # 'req_avail'
    type: str  # 'slo' | 'rps' | 'budget' | 'compliance'
    target: str
    notes: str | None = None


class Variable(Document):
    type: str
    default: Any = None
    description: str | None = None


# --- change-set documents --------------------------------------------------------------------


class ValidationIssue(Document):
    code: str  # stable 'OCTO_WH_001'
    message: str
    severity: Severity = Severity.HIGH
    blocking: bool = True  # violation (True) vs warning (False)
    path: str | None = None
    target_id: UUID | str | None = None
    fix: dict[str, Any] | None = None  # suggested op(s)


class ValidationResult(Document):
    ok: bool
    issues: list[ValidationIssue] = []
    checked_at: datetime | None = None


class DecisionRecord(Document):
    summary: str
    rationale: str | None = None
    approved_by: str | None = None


class ProposalDiff(Document):
    added: list[str] = []
    changed: list[str] = []
    removed: list[str] = []
    renamed: dict[str, str] = {}


class ProposalImpact(Document):
    blast_radius: list[str] = []
    cost_delta_cents: int | None = None
    findings_delta: int | None = None
    notes: list[str] = []


class ConflictSide(Document):
    """One side of a conflict, with its provenance (08 §7.2 rule 2)."""

    value: Any = None
    authority: Authority
    source: str | None = None
    ref: str | None = None
    at: datetime | None = None
    revision: int | None = None

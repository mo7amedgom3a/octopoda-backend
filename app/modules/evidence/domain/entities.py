"""Evidence entities: runs, append-only evidence, findings, waivers and cost estimates.

Evidence is never edited: a new run appends records and supersedes older ones for display.
Evidence survives component deletion (``orphaned_at``) (08 §3.5, EV-4).
"""

from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import Field

from app.modules.evidence.domain.value_objects import (
    Artifact,
    CostAssumptions,
    CostBasis,
    EvidenceType,
    FindingFix,
    FindingStatus,
    PlanSummary,
    RunKind,
    RunStatus,
    StepStatus,
    TargetType,
    Tool,
)
from app.shared.clock import utcnow
from app.shared.entity import Entity, Record
from app.shared.vocabulary import ActorRef, Severity


class Run(Entity):
    org_id: UUID
    architecture_id: UUID
    version_id: UUID | None = None
    graph_revision: int | None = None
    kind: RunKind
    trigger: str  # 'manual' | 'version.created' | 'ci' | 'schedule'
    status: RunStatus = RunStatus.QUEUED
    requested_by: ActorRef
    workflow_id: str | None = None  # Temporal workflow id
    sandbox_id: str | None = None
    plan_summary: PlanSummary | None = None
    tool_versions: dict[str, str] = {}
    artifacts: list[Artifact] = []
    error: dict[str, Any] | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class RunStep(Entity):
    org_id: UUID
    run_id: UUID
    name: str  # plan | checkov | trivy | tflint | opa | infracost
    status: StepStatus = StepStatus.PENDING
    attempt: int = 1
    duration_ms: int | None = None
    output: dict[str, Any] | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class Evidence(Entity):
    """Generic append-only evidence record; findings/costs are typed projections of it."""

    org_id: UUID
    architecture_id: UUID
    version_id: UUID | None = None
    run_id: UUID | None = None
    type: EvidenceType
    source: str  # tool name / adapter component
    source_version: str | None = None
    idempotency_key: str  # (source, sourceVersion, targets, observedAt) or explicit key
    payload: dict[str, Any] = {}
    observed_at: datetime
    superseded_by: UUID | None = None
    orphaned_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class EvidenceTarget(Record):
    """Evidence → graph subject link (component, connection, architecture or version)."""

    evidence_id: UUID
    target_type: TargetType
    target_id: UUID
    org_id: UUID


class Finding(Entity):
    org_id: UUID
    evidence_id: UUID
    architecture_id: UUID
    version_id: UUID | None = None
    run_id: UUID | None = None
    rule_id: str  # 'CKV_AWS_145', 'OCTO_IAM_01'
    tool: Tool
    severity: Severity
    component_id: UUID | None = None
    connection_id: UUID | None = None
    title: str
    message: str
    frameworks: list[str] = []
    file: str | None = None
    line: int | None = None
    fix: FindingFix | None = None
    fingerprint: str  # stable across runs: rule + subject + location
    status: FindingStatus = FindingStatus.OPEN
    first_seen_at: datetime
    last_seen_at: datetime
    #: Set while the component/connection it points at is gone from the architecture's newest
    #: version; cleared if the subject comes back (a restore). Evidence is never deleted.
    orphaned_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class FindingWaiver(Entity):
    org_id: UUID
    fingerprint: str
    reason: str
    waived_by: UUID
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class CostEstimate(Entity):
    org_id: UUID
    architecture_id: UUID
    version_id: UUID | None = None
    run_id: UUID | None = None
    evidence_id: UUID | None = None
    total_cents: int
    currency: str = "USD"
    basis: CostBasis = CostBasis.ESTIMATE
    assumptions: CostAssumptions
    unallocated_cents: int = 0
    price_date: date
    created_at: datetime = Field(default_factory=utcnow)


class CostLine(Entity):
    org_id: UUID
    estimate_id: UUID
    component_id: UUID | None = None
    label: str
    monthly_cents: int
    usage: dict[str, Any] = {}
    price_refs: list[dict[str, Any]] = []


class ScanPolicy(Entity):
    """Per-project evidence automation: scan each new version once edits go quiet.

    On by default (a project with no saved policy is scanned); a project can opt out."""

    org_id: UUID
    project_id: UUID
    auto_scan: bool = True
    updated_by: ActorRef | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class VersionWatch(Record):
    """Sweeper bookkeeping, one row per architecture: the newest version already processed
    (orphans marked) and whether its auto-scan is still waiting for a free slot."""

    architecture_id: UUID
    org_id: UUID
    project_id: UUID
    last_version_id: UUID
    scan_pending: bool = False
    run_id: UUID | None = None
    processed_at: datetime = Field(default_factory=utcnow)

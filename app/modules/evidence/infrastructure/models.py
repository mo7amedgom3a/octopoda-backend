"""Evidence tables (Postgres schema ``evidence``). Append-only except run/step status."""

from datetime import date, datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mixins import CreatedAtMixin, IdMixin, TenantMixin, TimestampsMixin
from app.core.db.types import JSONB, TEXT_ARRAY, index, str_enum
from app.modules.evidence.domain.value_objects import (
    CostBasis,
    EvidenceType,
    FindingStatus,
    RunKind,
    RunStatus,
    StepStatus,
    TargetType,
    Tool,
)
from app.shared.vocabulary import Severity

SCHEMA = "evidence"


class RunRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "runs"
    __table_args__ = (
        index("runs", "org_id", "architecture_id", "created_at"),
        index("runs", "version_id"),
        index("runs", "workflow_id"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    version_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    graph_revision: Mapped[int | None] = mapped_column(sa.BigInteger())
    kind: Mapped[RunKind] = mapped_column(str_enum(RunKind))
    trigger: Mapped[str] = mapped_column(sa.String(32))
    status: Mapped[RunStatus] = mapped_column(str_enum(RunStatus))
    requested_by: Mapped[dict[str, Any]] = mapped_column(JSONB)
    workflow_id: Mapped[str | None] = mapped_column(sa.String(255))
    sandbox_id: Mapped[str | None] = mapped_column(sa.String(255))
    plan_summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    tool_versions: Mapped[dict[str, Any]] = mapped_column(JSONB)
    artifacts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    started_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class RunStepRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "run_steps"
    __table_args__ = (
        index("run_steps", "run_id", "name", "attempt", unique=True),
        index("run_steps", "org_id", "run_id"),
        {"schema": SCHEMA},
    )

    run_id: Mapped[UUID] = mapped_column(sa.Uuid())
    name: Mapped[str] = mapped_column(sa.String(32))
    status: Mapped[StepStatus] = mapped_column(str_enum(StepStatus))
    attempt: Mapped[int] = mapped_column(sa.Integer())
    duration_ms: Mapped[int | None] = mapped_column(sa.Integer())
    output: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    started_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class EvidenceRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "evidence"
    __table_args__ = (
        index("evidence", "org_id", "idempotency_key", unique=True),
        index("evidence", "org_id", "architecture_id", "type"),
        index("evidence", "version_id"),
        index("evidence", "run_id"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    version_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    run_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    type: Mapped[EvidenceType] = mapped_column(str_enum(EvidenceType))
    source: Mapped[str] = mapped_column(sa.String(64))
    source_version: Mapped[str | None] = mapped_column(sa.String(32))
    idempotency_key: Mapped[str] = mapped_column(sa.String(255))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    observed_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    superseded_by: Mapped[UUID | None] = mapped_column(sa.Uuid())
    orphaned_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class EvidenceTargetRow(TenantMixin, Base):
    __tablename__ = "evidence_targets"
    __table_args__ = (
        index("evidence_targets", "org_id", "target_id"),
        {"schema": SCHEMA},
    )

    evidence_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    target_type: Mapped[TargetType] = mapped_column(str_enum(TargetType), primary_key=True)
    target_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)


class FindingRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "findings"
    __table_args__ = (
        index(
            "findings",
            "org_id",
            "version_id",
            "severity",
            postgresql_where=sa.text("status = 'open'"),
        ),
        index("findings", "org_id", "architecture_id", "fingerprint"),
        index("findings", "org_id", "version_id", "fingerprint", unique=True),
        index("findings", "component_id"),
        index("findings", "connection_id"),
        index("findings", "evidence_id"),
        index("findings", "org_id", "architecture_id", "orphaned_at"),
        {"schema": SCHEMA},
    )

    evidence_id: Mapped[UUID] = mapped_column(sa.Uuid())
    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    version_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    run_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    rule_id: Mapped[str] = mapped_column(sa.String(64))
    tool: Mapped[Tool] = mapped_column(str_enum(Tool))
    severity: Mapped[Severity] = mapped_column(str_enum(Severity))
    component_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    connection_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    title: Mapped[str] = mapped_column(sa.Text())
    message: Mapped[str] = mapped_column(sa.Text())
    frameworks: Mapped[list[str]] = mapped_column(TEXT_ARRAY)
    file: Mapped[str | None] = mapped_column(sa.Text())
    line: Mapped[int | None] = mapped_column(sa.Integer())
    fix: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    fingerprint: Mapped[str] = mapped_column(sa.String(128))
    status: Mapped[FindingStatus] = mapped_column(str_enum(FindingStatus))
    first_seen_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    orphaned_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class FindingWaiverRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "finding_waivers"
    __table_args__ = (index("finding_waivers", "org_id", "fingerprint"), {"schema": SCHEMA})

    fingerprint: Mapped[str] = mapped_column(sa.String(128))
    reason: Mapped[str] = mapped_column(sa.Text())
    waived_by: Mapped[UUID] = mapped_column(sa.Uuid())
    expires_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class CostEstimateRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "cost_estimates"
    __table_args__ = (
        index("cost_estimates", "org_id", "architecture_id", "created_at"),
        index("cost_estimates", "version_id"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    version_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    run_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    evidence_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    total_cents: Mapped[int] = mapped_column(sa.BigInteger())
    currency: Mapped[str] = mapped_column(sa.String(3))
    basis: Mapped[CostBasis] = mapped_column(str_enum(CostBasis))
    assumptions: Mapped[dict[str, Any]] = mapped_column(JSONB)
    unallocated_cents: Mapped[int] = mapped_column(sa.BigInteger())
    price_date: Mapped[date] = mapped_column(sa.Date())


class CostLineRow(IdMixin, TenantMixin, Base):
    __tablename__ = "cost_lines"
    __table_args__ = (
        index("cost_lines", "org_id", "estimate_id"),
        index("cost_lines", "component_id"),
        {"schema": SCHEMA},
    )

    estimate_id: Mapped[UUID] = mapped_column(sa.Uuid())
    component_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    label: Mapped[str] = mapped_column(sa.Text())
    monthly_cents: Mapped[int] = mapped_column(sa.BigInteger())
    usage: Mapped[dict[str, Any]] = mapped_column(JSONB)
    price_refs: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)


class ScanPolicyRow(IdMixin, TenantMixin, TimestampsMixin, Base):
    __tablename__ = "scan_policies"
    __table_args__ = (index("scan_policies", "org_id", "project_id", unique=True), {"schema": SCHEMA})

    project_id: Mapped[UUID] = mapped_column(sa.Uuid())
    auto_scan: Mapped[bool] = mapped_column(sa.Boolean(), default=False)
    updated_by: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class VersionWatchRow(TenantMixin, Base):
    __tablename__ = "version_watch"
    __table_args__ = (
        index("version_watch", "org_id", "architecture_id"),
        index("version_watch", "scan_pending", postgresql_where=sa.text("scan_pending")),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    project_id: Mapped[UUID] = mapped_column(sa.Uuid())
    last_version_id: Mapped[UUID] = mapped_column(sa.Uuid())
    scan_pending: Mapped[bool] = mapped_column(sa.Boolean(), default=False)
    run_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    processed_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))

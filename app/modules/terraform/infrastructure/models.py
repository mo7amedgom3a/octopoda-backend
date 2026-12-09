"""Terraform tables (Postgres schema ``terraform``)."""

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mixins import CreatedAtMixin, IdMixin, TenantMixin, TimestampsMixin
from app.core.db.types import JSONB, index, str_enum
from app.modules.terraform.domain.generation_spec import PlanStatus
from app.modules.terraform.domain.value_objects import (
    ExportTarget,
    IacFormat,
    ImportSource,
    JobStatus,
    ManagedBy,
)

SCHEMA = "terraform"


class ImportJobRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "import_jobs"
    __table_args__ = (
        index("import_jobs", "org_id", "idempotency_key", unique=True),
        index("import_jobs", "org_id", "architecture_id", "created_at"),
        index("import_jobs", "architecture_id", "commit_sha"),
        {"schema": SCHEMA},
    )

    project_id: Mapped[UUID] = mapped_column(sa.Uuid())
    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    source: Mapped[ImportSource] = mapped_column(str_enum(ImportSource))
    format: Mapped[IacFormat] = mapped_column(str_enum(IacFormat))
    commit_sha: Mapped[str | None] = mapped_column(sa.String(64))
    branch: Mapped[str | None] = mapped_column(sa.Text())
    base_commit: Mapped[str | None] = mapped_column(sa.String(64))
    root_path: Mapped[str | None] = mapped_column(sa.Text())
    plan_uri: Mapped[str | None] = mapped_column(sa.Text())
    files_manifest: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    status: Mapped[JobStatus] = mapped_column(str_enum(JobStatus))
    workflow_id: Mapped[str | None] = mapped_column(sa.String(255))
    coverage: Mapped[dict[str, Any]] = mapped_column(JSONB)
    unmapped: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    redaction_count: Mapped[int] = mapped_column(sa.Integer())
    change_set_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    version_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    idempotency_key: Mapped[str] = mapped_column(sa.String(255))
    requested_by: Mapped[dict[str, Any]] = mapped_column(JSONB)
    started_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class ExportJobRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "export_jobs"
    __table_args__ = (
        index("export_jobs", "org_id", "architecture_id", "created_at"),
        index("export_jobs", "version_id", "target"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    version_id: Mapped[UUID] = mapped_column(sa.Uuid())
    target: Mapped[ExportTarget] = mapped_column(str_enum(ExportTarget))
    status: Mapped[JobStatus] = mapped_column(str_enum(JobStatus))
    bundle_uri: Mapped[str | None] = mapped_column(sa.Text())
    bundle_hash: Mapped[str | None] = mapped_column(sa.String(64))
    diagnostics: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    workflow_id: Mapped[str | None] = mapped_column(sa.String(255))
    requested_by: Mapped[dict[str, Any]] = mapped_column(JSONB)
    finished_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class TerraformPlanRow(IdMixin, TenantMixin, TimestampsMixin, Base):
    __tablename__ = "plans"
    __table_args__ = (
        index("plans", "org_id", "architecture_id", "created_at"),
        index("plans", "architecture_id", "status"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    base_revision: Mapped[int] = mapped_column(sa.Integer())
    spec: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[PlanStatus] = mapped_column(str_enum(PlanStatus, length=16))
    summary: Mapped[str | None] = mapped_column(sa.Text())
    validation: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    run_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    created_by: Mapped[dict[str, Any]] = mapped_column(JSONB)
    approved_by: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    approved_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class FileOwnershipRow(IdMixin, TenantMixin, Base):
    __tablename__ = "file_ownership"
    __table_args__ = (
        index("file_ownership", "architecture_id", "path", unique=True),
        index("file_ownership", "org_id", "architecture_id"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    path: Mapped[str] = mapped_column(sa.Text())
    managed_by: Mapped[ManagedBy] = mapped_column(str_enum(ManagedBy))
    last_hash: Mapped[str | None] = mapped_column(sa.String(64))
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))

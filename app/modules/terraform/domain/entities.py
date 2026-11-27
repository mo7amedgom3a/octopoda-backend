"""Terraform entities: import jobs (plan.json → change set), export jobs (graph → HCL) and
per-file ownership used by the sync loop. Artifacts (plans, bundles) live in S3."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import Field

from app.modules.terraform.domain.value_objects import (
    Coverage,
    ExportTarget,
    IacFormat,
    ImportSource,
    JobStatus,
    ManagedBy,
    SourceFile,
    UnmappedResource,
)
from app.shared.clock import utcnow
from app.shared.entity import Entity
from app.shared.vocabulary import ActorRef


class ImportJob(Entity):
    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    source: ImportSource
    format: IacFormat = IacFormat.TERRAFORM
    commit_sha: str | None = None
    branch: str | None = None
    base_commit: str | None = None
    root_path: str | None = None
    plan_uri: str | None = None  # sanitized plan.json in S3
    files_manifest: list[SourceFile] = []
    status: JobStatus = JobStatus.QUEUED
    workflow_id: str | None = None
    coverage: Coverage = Field(default_factory=Coverage)
    unmapped: list[UnmappedResource] = []
    redaction_count: int = 0
    change_set_id: UUID | None = None  # the proposal produced by the import
    version_id: UUID | None = None
    error: dict[str, Any] | None = None
    idempotency_key: str
    requested_by: ActorRef
    created_at: datetime = Field(default_factory=utcnow)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ExportJob(Entity):
    org_id: UUID
    architecture_id: UUID
    version_id: UUID
    target: ExportTarget
    status: JobStatus = JobStatus.QUEUED
    bundle_uri: str | None = None
    bundle_hash: str | None = None
    diagnostics: list[dict[str, Any]] = []
    workflow_id: str | None = None
    requested_by: ActorRef
    created_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None


class FileOwnership(Entity):
    org_id: UUID
    architecture_id: UUID
    path: str
    managed_by: ManagedBy
    last_hash: str | None = None
    updated_at: datetime = Field(default_factory=utcnow)

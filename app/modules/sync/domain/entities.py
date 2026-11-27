"""Sync entities: adapter registry, per-project adapter health (Sync Health), attempts and
quarantine. A read model and registry — workflows own their work and report here (D12)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import Field

from app.modules.sync.domain.value_objects import (
    AdapterManifest,
    AttemptStatus,
    HealthStatus,
    QuarantineStatus,
    SyncCoverage,
)
from app.shared.clock import utcnow
from app.shared.entity import Entity


class AdapterRegistration(Entity):
    """A registered adapter manifest (global). An adapter without one is rejected (08 §9)."""

    component: str  # 'terraform-import'
    contract_version: str
    schema_version: str
    manifest: AdapterManifest
    enabled: bool = True
    created_at: datetime = Field(default_factory=utcnow)


class AdapterState(Entity):
    """Sync Health of one adapter for one project (08 §5.4)."""

    org_id: UUID
    project_id: UUID
    component: str
    status: HealthStatus = HealthStatus.HEALTHY
    last_attempt_at: datetime | None = None
    last_success_at: datetime | None = None
    lag_seconds: int | None = None
    expected_interval_s: int | None = None
    coverage: SyncCoverage | None = None
    cursor: str | None = None
    error: dict[str, Any] | None = None
    updated_at: datetime = Field(default_factory=utcnow)


class SyncAttempt(Entity):
    org_id: UUID
    project_id: UUID
    component: str
    trigger: str
    idempotency_key: str | None = None
    status: AttemptStatus = AttemptStatus.RUNNING
    change_set_id: UUID | None = None
    evidence_ids: list[UUID] = []
    error: dict[str, Any] | None = None
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None


class QuarantineItem(Entity):
    """A payload that could not be applied; kept, visible and replayable (I10)."""

    org_id: UUID
    project_id: UUID
    component: str
    reason_code: str
    payload_uri: str | None = None
    payload: dict[str, Any] | None = None  # small payloads inline; large ones in S3
    attempts: int = 0
    status: QuarantineStatus = QuarantineStatus.QUARANTINED
    replayed_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)

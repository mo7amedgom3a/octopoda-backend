"""Sync tables (Postgres schema ``sync``)."""

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mixins import CreatedAtMixin, IdMixin, TenantMixin
from app.core.db.types import JSONB, UUID_ARRAY, index, str_enum
from app.modules.sync.domain.value_objects import AttemptStatus, HealthStatus, QuarantineStatus

SCHEMA = "sync"


class AdapterRegistrationRow(IdMixin, CreatedAtMixin, Base):
    """Global registry of adapter manifests (no tenant)."""

    __tablename__ = "adapter_manifests"
    __table_args__ = (
        index("adapter_manifests", "component", "contract_version", unique=True),
        {"schema": SCHEMA},
    )

    component: Mapped[str] = mapped_column(sa.String(64))
    contract_version: Mapped[str] = mapped_column(sa.String(16))
    schema_version: Mapped[str] = mapped_column(sa.String(16))
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONB)
    enabled: Mapped[bool] = mapped_column(sa.Boolean())


class AdapterStateRow(IdMixin, TenantMixin, Base):
    __tablename__ = "adapter_states"
    __table_args__ = (
        index("adapter_states", "project_id", "component", unique=True),
        index("adapter_states", "org_id", "status"),
        {"schema": SCHEMA},
    )

    project_id: Mapped[UUID] = mapped_column(sa.Uuid())
    component: Mapped[str] = mapped_column(sa.String(64))
    status: Mapped[HealthStatus] = mapped_column(str_enum(HealthStatus))
    last_attempt_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    lag_seconds: Mapped[int | None] = mapped_column(sa.Integer())
    expected_interval_s: Mapped[int | None] = mapped_column(sa.Integer())
    coverage: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    cursor: Mapped[str | None] = mapped_column(sa.Text())
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class SyncAttemptRow(IdMixin, TenantMixin, Base):
    __tablename__ = "sync_attempts"
    __table_args__ = (
        index("sync_attempts", "org_id", "project_id", "component", "started_at"),
        index("sync_attempts", "idempotency_key"),
        {"schema": SCHEMA},
    )

    project_id: Mapped[UUID] = mapped_column(sa.Uuid())
    component: Mapped[str] = mapped_column(sa.String(64))
    trigger: Mapped[str] = mapped_column(sa.String(64))
    idempotency_key: Mapped[str | None] = mapped_column(sa.String(255))
    status: Mapped[AttemptStatus] = mapped_column(str_enum(AttemptStatus))
    change_set_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    evidence_ids: Mapped[list[UUID]] = mapped_column(UUID_ARRAY)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    started_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class QuarantineItemRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "quarantine_items"
    __table_args__ = (
        index("quarantine_items", "org_id", "project_id", "status"),
        {"schema": SCHEMA},
    )

    project_id: Mapped[UUID] = mapped_column(sa.Uuid())
    component: Mapped[str] = mapped_column(sa.String(64))
    reason_code: Mapped[str] = mapped_column(sa.String(64))
    payload_uri: Mapped[str | None] = mapped_column(sa.Text())
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    attempts: Mapped[int] = mapped_column(sa.Integer())
    status: Mapped[QuarantineStatus] = mapped_column(str_enum(QuarantineStatus))
    replayed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))

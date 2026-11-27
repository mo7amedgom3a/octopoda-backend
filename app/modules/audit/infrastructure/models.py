"""Audit tables (Postgres schema ``audit``). Append-only; partition by month when volume grows
(PK becomes ``(id, occurred_at)``)."""

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mixins import IdMixin, TenantMixin
from app.core.db.types import JSONB, index, str_enum
from app.shared.vocabulary import ActorType

SCHEMA = "audit"


class AuditEventRow(IdMixin, TenantMixin, Base):
    __tablename__ = "events"
    __table_args__ = (
        index("events", "org_id", "occurred_at"),
        index("events", "org_id", "subject_type", "subject_id"),
        index("events", "org_id", "actor_id"),
        index("events", "org_id", "action"),
        {"schema": SCHEMA},
    )

    actor_type: Mapped[ActorType] = mapped_column(str_enum(ActorType))
    actor_id: Mapped[str] = mapped_column(sa.String(64))
    actor: Mapped[dict[str, Any]] = mapped_column(JSONB)
    action: Mapped[str] = mapped_column(sa.String(64))
    subject_type: Mapped[str] = mapped_column(sa.String(32))
    subject_id: Mapped[str] = mapped_column(sa.String(64))
    project_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    architecture_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    request_id: Mapped[str | None] = mapped_column(sa.String(64))
    ip: Mapped[str | None] = mapped_column(postgresql.INET())
    user_agent: Mapped[str | None] = mapped_column(sa.Text())
    occurred_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))

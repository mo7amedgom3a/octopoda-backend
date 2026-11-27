"""Transactional outbox (Postgres schema ``core``).

Written in the same transaction as the state change; a relay publishes rows to Redis/WebSocket
and marks ``published_at``. Consumers dedupe by event ``id`` (at-least-once, 08 §4.5).
"""

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from pydantic import Field
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mixins import IdMixin, TenantMixin
from app.core.db.types import JSONB, index
from app.shared.clock import utcnow
from app.shared.entity import Entity

SCHEMA = "core"


class OutboxEventRow(IdMixin, TenantMixin, Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        index("outbox_events", "org_id", "occurred_at"),
        index("outbox_events", "occurred_at", postgresql_where=sa.text("published_at IS NULL")),
        index("outbox_events", "aggregate_type", "aggregate_id"),
        {"schema": SCHEMA},
    )

    event_type: Mapped[str] = mapped_column(sa.String(64))  # 'graph.patched'
    aggregate_type: Mapped[str] = mapped_column(sa.String(32))  # 'architecture'
    aggregate_id: Mapped[UUID] = mapped_column(sa.Uuid())
    architecture_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    revision: Mapped[int | None] = mapped_column(sa.BigInteger())
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    occurred_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(sa.Integer())
    last_error: Mapped[str | None] = mapped_column(sa.Text())


class OutboxEvent(Entity):
    org_id: UUID
    event_type: str
    aggregate_type: str
    aggregate_id: UUID
    architecture_id: UUID | None = None
    revision: int | None = None
    payload: dict[str, Any] = {}
    occurred_at: datetime = Field(default_factory=utcnow)
    published_at: datetime | None = None
    attempts: int = 0
    last_error: str | None = None

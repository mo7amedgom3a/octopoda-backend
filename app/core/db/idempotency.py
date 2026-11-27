"""HTTP idempotency keys (Postgres schema ``core``).

Every POST that starts work takes an ``Idempotency-Key``; a repeat within the TTL returns the
stored response. Uniqueness on (org_id, scope, key) makes concurrent repeats safe.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from pydantic import Field
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mixins import CreatedAtMixin, IdMixin, TenantMixin
from app.core.db.types import JSONB, index
from app.shared.clock import utcnow
from app.shared.entity import Entity

SCHEMA = "core"


class IdempotencyKeyRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (
        index("idempotency_keys", "org_id", "scope", "key", unique=True),
        index("idempotency_keys", "expires_at"),
        {"schema": SCHEMA},
    )

    scope: Mapped[str] = mapped_column(sa.String(128))  # 'POST /v1/…/change-sets'
    key: Mapped[str] = mapped_column(sa.String(255))
    request_hash: Mapped[str] = mapped_column(sa.String(64))
    status_code: Mapped[int | None] = mapped_column(sa.Integer())
    response: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class IdempotencyKey(Entity):
    org_id: UUID
    scope: str
    key: str
    request_hash: str
    status_code: int | None = None
    response: dict[str, Any] | None = None
    created_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime

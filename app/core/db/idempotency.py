"""HTTP idempotency keys (Postgres schema ``core``).

Every POST that starts work takes an ``Idempotency-Key``; a repeat within the TTL returns the
stored response. Uniqueness on (org_id, scope, key) makes concurrent repeats safe.
"""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mapping import to_entity, to_row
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


async def get_response(session: AsyncSession, *, org_id: UUID, scope: str, key: str) -> IdempotencyKey | None:
    """The stored row for a POST replay, if it is still inside its TTL."""
    row = await session.scalar(
        sa.select(IdempotencyKeyRow)
        .where(
            IdempotencyKeyRow.org_id == org_id,
            IdempotencyKeyRow.scope == scope,
            IdempotencyKeyRow.key == key,
        )
        .limit(1)
    )
    if row is None:
        return None
    record = to_entity(IdempotencyKey, row)
    return record if record.expires_at > utcnow() else None


async def store_response(
    session: AsyncSession,
    *,
    org_id: UUID,
    scope: str,
    key: str,
    request_hash: str,
    response: dict[str, Any],
    status_code: int = 202,
    ttl_hours: int = 24,
) -> None:
    """Remember a work-starting POST so a retry returns the same job instead of a second one."""
    now = utcnow()
    row = to_row(
        IdempotencyKey(
            org_id=org_id,
            scope=scope,
            key=key,
            request_hash=request_hash,
            status_code=status_code,
            response=response,
            created_at=now,
            expires_at=now + timedelta(hours=ttl_hours),
        ),
        IdempotencyKeyRow,
    )
    session.add(row)
    await session.flush()


__all__ = ["IdempotencyKey", "IdempotencyKeyRow", "get_response", "store_response"]

"""Common ORM column mixins. Values are produced by the application (Python-side defaults),
never by the database (no ``server_default``)."""

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.clock import utcnow
from app.shared.ids import new_id

__all__ = [
    "ArchivedMixin",
    "CreatedAtMixin",
    "IdMixin",
    "SoftDeleteMixin",
    "TenantMixin",
    "TimestampsMixin",
    "utcnow",
]


class IdMixin:
    """UUIDv7 primary key generated in Python."""

    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True, default=new_id, sort_order=-100)


class TenantMixin:
    """Tenant scope. Every tenant table indexes ``org_id`` first (declared per table)."""

    org_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False, sort_order=-90)


class CreatedAtMixin:
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), default=utcnow, nullable=False, sort_order=90
    )


class TimestampsMixin(CreatedAtMixin):
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False, sort_order=91
    )


class SoftDeleteMixin:
    deleted_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), sort_order=92)


class ArchivedMixin:
    archived_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), sort_order=92)

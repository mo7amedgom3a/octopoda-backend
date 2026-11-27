"""Layout tables (Postgres schema ``layout``)."""

from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mixins import IdMixin, TenantMixin, TimestampsMixin
from app.core.db.types import JSONB, TEXT_ARRAY, index, str_enum
from app.modules.layout.domain.value_objects import Lens

SCHEMA = "layout"


class LayoutRow(IdMixin, TenantMixin, TimestampsMixin, Base):
    __tablename__ = "layouts"
    __table_args__ = (
        index(
            "layouts",
            "architecture_id",
            "view_id",
            "user_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        index("layouts", "org_id", "architecture_id"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    view_id: Mapped[str] = mapped_column(sa.String(64))
    user_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    lens: Mapped[Lens] = mapped_column(str_enum(Lens))
    revision: Mapped[int] = mapped_column(sa.BigInteger())
    viewport: Mapped[dict[str, Any]] = mapped_column(JSONB)
    nodes: Mapped[dict[str, Any]] = mapped_column(JSONB)
    edges: Mapped[dict[str, Any]] = mapped_column(JSONB)
    hidden: Mapped[list[str]] = mapped_column(TEXT_ARRAY)
    updated_by: Mapped[UUID | None] = mapped_column(sa.Uuid())

"""ORM models for the cost module (Postgres schema ``cost``).

``skus`` and ``price_sources`` are global (no ``org_id``): public list prices are the same for
every tenant. ``usage_assumptions`` is per architecture (one row each).
"""

from datetime import date, datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mixins import IdMixin, TimestampsMixin
from app.core.db.types import JSONB, index, str_enum
from app.modules.cost.domain.value_objects import PriceSourceKind, PurchaseOption
from app.shared.vocabulary import Provider

SCHEMA = "cost"


class SkuRow(IdMixin, TimestampsMixin, Base):
    __tablename__ = "skus"
    __table_args__ = (
        index("skus", "provider", "service_code", "region", "sku_code", "purchase_option", unique=True),
        index("skus", "provider", "region"),
        index("skus", "attributes", postgresql_using="gin"),
        {"schema": SCHEMA},
    )

    provider: Mapped[Provider] = mapped_column(str_enum(Provider, 16))
    service_code: Mapped[str] = mapped_column(sa.String(64))
    region: Mapped[str] = mapped_column(sa.String(32))
    sku_code: Mapped[str] = mapped_column(sa.String(128))
    purchase_option: Mapped[PurchaseOption] = mapped_column(str_enum(PurchaseOption))
    billing_unit: Mapped[str] = mapped_column(sa.String(32))
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB)
    tiers: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    currency: Mapped[str] = mapped_column(sa.String(3))
    source: Mapped[PriceSourceKind] = mapped_column(str_enum(PriceSourceKind))
    effective_date: Mapped[date] = mapped_column(sa.Date())


class PriceSourceRow(IdMixin, TimestampsMixin, Base):
    __tablename__ = "price_sources"
    __table_args__ = (
        index("price_sources", "provider", "kind", "name", unique=True),
        {"schema": SCHEMA},
    )

    provider: Mapped[Provider] = mapped_column(str_enum(Provider, 16))
    kind: Mapped[PriceSourceKind] = mapped_column(str_enum(PriceSourceKind))
    name: Mapped[str] = mapped_column(sa.String(255))
    source_url: Mapped[str | None] = mapped_column(sa.Text())
    effective_date: Mapped[date] = mapped_column(sa.Date())
    checksum: Mapped[str] = mapped_column(sa.String(64))
    sku_count: Mapped[int] = mapped_column(sa.Integer())
    fetched_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class UsageAssumptionRow(TimestampsMixin, Base):
    __tablename__ = "usage_assumptions"
    __table_args__ = (
        index("usage_assumptions", "org_id"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    org_id: Mapped[UUID] = mapped_column(sa.Uuid())
    profile: Mapped[str] = mapped_column(sa.String(16))
    usage_overrides: Mapped[dict[str, Any]] = mapped_column(JSONB)
    service_usage: Mapped[dict[str, Any]] = mapped_column(JSONB)

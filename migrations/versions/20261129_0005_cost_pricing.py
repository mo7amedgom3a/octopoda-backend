"""cost module: normalized SKU catalog + price sources; retire catalog's unused price tables.

The in-house cost engine owns pricing data now (``app/modules/cost``). ``catalog.prices`` and
``catalog.price_dimensions`` were created by 0002 but never written or read; they are dropped here.

Revision ID: 0005_cost_pricing
Revises: 0004_catalog_attr_default
Create Date: 2026-11-29 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_cost_pricing"
down_revision: str | None = "0004_catalog_attr_default"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSONB = postgresql.JSONB(none_as_null=True, astext_type=sa.Text())


def upgrade() -> None:
    op.execute('CREATE SCHEMA IF NOT EXISTS "cost"')
    op.create_table(
        "skus",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("service_code", sa.String(length=64), nullable=False),
        sa.Column("region", sa.String(length=32), nullable=False),
        sa.Column("sku_code", sa.String(length=128), nullable=False),
        sa.Column("purchase_option", sa.String(length=32), nullable=False),
        sa.Column("billing_unit", sa.String(length=32), nullable=False),
        sa.Column("attributes", _JSONB, nullable=False),
        sa.Column("tiers", _JSONB, nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_skus")),
        schema="cost",
    )
    op.create_index(
        "uq_skus_provider_service_code_region_sku_code_purchase_option",
        "skus",
        ["provider", "service_code", "region", "sku_code", "purchase_option"],
        unique=True,
        schema="cost",
    )
    op.create_index("ix_skus_provider_region", "skus", ["provider", "region"], unique=False, schema="cost")
    op.create_index(
        "ix_skus_attributes", "skus", ["attributes"], unique=False, schema="cost", postgresql_using="gin"
    )
    op.create_table(
        "price_sources",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("sku_count", sa.Integer(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_price_sources")),
        schema="cost",
    )
    op.create_index(
        "uq_price_sources_provider_kind_name",
        "price_sources",
        ["provider", "kind", "name"],
        unique=True,
        schema="cost",
    )

    op.drop_index("ix_prices_dimension_id_region_code", table_name="prices", schema="catalog")
    op.drop_table("prices", schema="catalog")
    op.drop_index("ix_price_dimensions_resource_type_id", table_name="price_dimensions", schema="catalog")
    op.drop_table("price_dimensions", schema="catalog")


def downgrade() -> None:
    op.create_table(
        "price_dimensions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("resource_type_id", sa.Uuid(), nullable=False),
        sa.Column("dimension", sa.String(length=64), nullable=False),
        sa.Column("unit", sa.String(length=32), nullable=False),
        sa.Column("usage_formula", _JSONB, nullable=True),
        sa.Column("sku_filter", _JSONB, nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_price_dimensions")),
        schema="catalog",
    )
    op.create_index(
        "ix_price_dimensions_resource_type_id",
        "price_dimensions",
        ["resource_type_id"],
        unique=False,
        schema="catalog",
    )
    op.create_table(
        "prices",
        sa.Column("provider_id", sa.String(length=16), nullable=False),
        sa.Column("sku", sa.String(length=128), nullable=False),
        sa.Column("tier_start", sa.Numeric(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("region_code", sa.String(length=32), nullable=True),
        sa.Column("dimension_id", sa.Uuid(), nullable=True),
        sa.Column("unit", sa.String(length=32), nullable=False),
        sa.Column("price_micros", sa.BigInteger(), nullable=False),
        sa.Column("effective_to", sa.Date(), nullable=True),
        sa.PrimaryKeyConstraint("provider_id", "sku", "tier_start", "effective_from", name=op.f("pk_prices")),
        schema="catalog",
    )
    op.create_index(
        "ix_prices_dimension_id_region_code",
        "prices",
        ["dimension_id", "region_code"],
        unique=False,
        schema="catalog",
    )

    op.drop_index("uq_price_sources_provider_kind_name", table_name="price_sources", schema="cost")
    op.drop_table("price_sources", schema="cost")
    op.drop_index("ix_skus_attributes", table_name="skus", schema="cost")
    op.drop_index("ix_skus_provider_region", table_name="skus", schema="cost")
    op.drop_index(
        "uq_skus_provider_service_code_region_sku_code_purchase_option", table_name="skus", schema="cost"
    )
    op.drop_table("skus", schema="cost")
    op.execute('DROP SCHEMA IF EXISTS "cost"')

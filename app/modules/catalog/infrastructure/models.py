"""Catalog tables (Postgres schema ``catalog``). Global and read-mostly: no ``org_id``."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mixins import CreatedAtMixin, IdMixin
from app.core.db.types import JSONB, TEXT_ARRAY, UUID_ARRAY, index, str_enum
from app.modules.catalog.domain.icons import IconSet, IconTheme
from app.modules.catalog.domain.value_objects import (
    MappingFidelity,
    ProviderStatus,
    ResourceRole,
    ServiceLifecycle,
    ValueType,
)
from app.shared.vocabulary import Intent, Severity

SCHEMA = "catalog"
_S = {"schema": SCHEMA}

# --- canonical taxonomy ----------------------------------------------------------------------


class CanonicalCategoryRow(Base):
    __tablename__ = "canonical_categories"
    __table_args__ = _S

    id: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    name: Mapped[str] = mapped_column(sa.Text())
    parent_id: Mapped[str | None] = mapped_column(sa.String(64))
    sort_order: Mapped[int] = mapped_column(sa.Integer())


class CanonicalKindRow(Base):
    __tablename__ = "canonical_kinds"
    __table_args__ = (index("canonical_kinds", "category_id"), _S)

    id: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    category_id: Mapped[str] = mapped_column(sa.String(64))
    name: Mapped[str] = mapped_column(sa.Text())
    is_container: Mapped[bool] = mapped_column(sa.Boolean())
    description: Mapped[str | None] = mapped_column(sa.Text())
    icon_key: Mapped[str | None] = mapped_column(sa.Text())


class CanonicalAttributeRow(Base):
    __tablename__ = "canonical_attributes"
    __table_args__ = _S

    id: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    name: Mapped[str] = mapped_column(sa.Text())
    value_type: Mapped[ValueType] = mapped_column(str_enum(ValueType))
    unit: Mapped[str | None] = mapped_column(sa.String(16))
    enum_values: Mapped[list[str] | None] = mapped_column(TEXT_ARRAY)


class CanonicalKindAttributeRow(Base):
    __tablename__ = "canonical_kind_attributes"
    __table_args__ = _S

    kind_id: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    attribute_id: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    required: Mapped[bool] = mapped_column(sa.Boolean())


# --- providers, scopes, regions --------------------------------------------------------------


class CloudProviderRow(Base):
    __tablename__ = "providers"
    __table_args__ = _S

    id: Mapped[str] = mapped_column(sa.String(16), primary_key=True)
    name: Mapped[str] = mapped_column(sa.Text())
    iac_namespaces: Mapped[list[str]] = mapped_column(TEXT_ARRAY)
    status: Mapped[ProviderStatus] = mapped_column(str_enum(ProviderStatus))


class ScopeLevelRow(Base):
    __tablename__ = "scope_levels"
    __table_args__ = _S

    provider_id: Mapped[str] = mapped_column(sa.String(16), primary_key=True)
    id: Mapped[str] = mapped_column(sa.String(32), primary_key=True)
    name: Mapped[str] = mapped_column(sa.Text())
    depth: Mapped[int] = mapped_column(sa.Integer())
    parent_id: Mapped[str | None] = mapped_column(sa.String(32))
    is_billing_boundary: Mapped[bool] = mapped_column(sa.Boolean())
    is_location: Mapped[bool] = mapped_column(sa.Boolean())


class RegionRow(Base):
    __tablename__ = "regions"
    __table_args__ = _S

    provider_id: Mapped[str] = mapped_column(sa.String(16), primary_key=True)
    code: Mapped[str] = mapped_column(sa.String(32), primary_key=True)
    name: Mapped[str] = mapped_column(sa.Text())
    geography: Mapped[str | None] = mapped_column(sa.Text())
    country_code: Mapped[str | None] = mapped_column(sa.String(2))
    zones: Mapped[list[str]] = mapped_column(TEXT_ARRAY)
    sovereign: Mapped[bool] = mapped_column(sa.Boolean())


# --- provider taxonomy -----------------------------------------------------------------------


class ProviderCategoryRow(IdMixin, Base):
    __tablename__ = "provider_categories"
    __table_args__ = (index("provider_categories", "provider_id", "slug", unique=True), _S)

    provider_id: Mapped[str] = mapped_column(sa.String(16))
    slug: Mapped[str] = mapped_column(sa.String(64))
    name: Mapped[str] = mapped_column(sa.Text())
    parent_id: Mapped[UUID | None] = mapped_column(sa.Uuid())


class ServiceRow(IdMixin, Base):
    __tablename__ = "services"
    __table_args__ = (index("services", "provider_id", "slug", unique=True), _S)

    provider_id: Mapped[str] = mapped_column(sa.String(16))
    slug: Mapped[str] = mapped_column(sa.String(64))
    name: Mapped[str] = mapped_column(sa.Text())
    category_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    pricing_code: Mapped[str | None] = mapped_column(sa.Text())
    docs_url: Mapped[str | None] = mapped_column(sa.Text())
    icon_key: Mapped[str | None] = mapped_column(sa.Text())
    lifecycle: Mapped[ServiceLifecycle] = mapped_column(str_enum(ServiceLifecycle))


class ResourceTypeRow(IdMixin, Base):
    __tablename__ = "resource_types"
    __table_args__ = (
        index("resource_types", "provider_id", "type_key", unique=True),
        index("resource_types", "provider_id", "service_id"),
        _S,
    )

    provider_id: Mapped[str] = mapped_column(sa.String(16))
    service_id: Mapped[UUID] = mapped_column(sa.Uuid())
    type_key: Mapped[str] = mapped_column(sa.String(128))
    native_type: Mapped[str | None] = mapped_column(sa.Text())
    display_name: Mapped[str] = mapped_column(sa.Text())
    scope_level: Mapped[str] = mapped_column(sa.String(32))
    role: Mapped[ResourceRole] = mapped_column(str_enum(ResourceRole))
    is_container: Mapped[bool] = mapped_column(sa.Boolean())
    latest_schema_version_id: Mapped[UUID | None] = mapped_column(sa.Uuid())


class ResourceSchemaVersionRow(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "resource_schema_versions"
    __table_args__ = (
        index("resource_schema_versions", "resource_type_id", "source", "source_version", unique=True),
        _S,
    )

    resource_type_id: Mapped[UUID] = mapped_column(sa.Uuid())
    source: Mapped[str] = mapped_column(sa.Text())
    source_version: Mapped[str] = mapped_column(sa.String(32))
    kind_version: Mapped[int] = mapped_column(sa.Integer())
    json_schema: Mapped[dict[str, Any]] = mapped_column(JSONB)
    defaults: Mapped[dict[str, Any]] = mapped_column(JSONB)
    ui_hints: Mapped[dict[str, Any]] = mapped_column(JSONB)
    required_attrs: Mapped[list[str]] = mapped_column(TEXT_ARRAY)
    schema_hash: Mapped[str] = mapped_column(sa.String(64))


class ResourceAttributeRow(Base):
    __tablename__ = "resource_attributes"
    __table_args__ = (index("resource_attributes", "canonical_attribute_id"), _S)

    resource_type_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    path: Mapped[str] = mapped_column(sa.Text(), primary_key=True)
    value_type: Mapped[ValueType] = mapped_column(str_enum(ValueType))
    default_value: Mapped[Any | None] = mapped_column(JSONB)
    sensitive: Mapped[bool] = mapped_column(sa.Boolean())
    forces_replacement: Mapped[bool] = mapped_column(sa.Boolean())
    canonical_attribute_id: Mapped[str | None] = mapped_column(sa.String(64))
    transform: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


# --- mappings --------------------------------------------------------------------------------


class KindMappingRow(Base):
    __tablename__ = "kind_mappings"
    __table_args__ = (index("kind_mappings", "resource_type_id"), _S)

    canonical_kind_id: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    resource_type_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    fidelity: Mapped[MappingFidelity] = mapped_column(str_enum(MappingFidelity))
    notes: Mapped[str | None] = mapped_column(sa.Text())


class CategoryMappingRow(Base):
    __tablename__ = "category_mappings"
    __table_args__ = _S

    provider_category_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    canonical_category_id: Mapped[str] = mapped_column(sa.String(64), primary_key=True)


# --- rules -----------------------------------------------------------------------------------


class ContainmentRuleRow(Base):
    __tablename__ = "containment_rules"
    __table_args__ = (index("containment_rules", "child_type_id"), _S)

    parent_type_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    child_type_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    via_attribute: Mapped[str] = mapped_column(sa.Text())
    required: Mapped[bool] = mapped_column(sa.Boolean())
    preferred_where: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class ConnectionRuleRow(IdMixin, Base):
    __tablename__ = "connection_rules"
    __table_args__ = (index("connection_rules", "from_kind_id", "to_kind_id", "intent", unique=True), _S)

    from_kind_id: Mapped[str] = mapped_column(sa.String(64))
    to_kind_id: Mapped[str] = mapped_column(sa.String(64))
    intent: Mapped[Intent] = mapped_column(str_enum(Intent))


class ConnectionImplementationRow(IdMixin, Base):
    __tablename__ = "connection_implementations"
    __table_args__ = (
        index(
            "connection_implementations",
            "connection_rule_id",
            "provider_id",
            "from_type_id",
            "to_type_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        _S,
    )

    connection_rule_id: Mapped[UUID] = mapped_column(sa.Uuid())
    provider_id: Mapped[str] = mapped_column(sa.String(16))
    from_type_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    to_type_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    injects: Mapped[dict[str, Any]] = mapped_column(JSONB)
    default_actions: Mapped[list[str]] = mapped_column(TEXT_ARRAY)
    compiles: Mapped[list[str]] = mapped_column(TEXT_ARRAY)


class CompanionRuleRow(IdMixin, Base):
    __tablename__ = "companion_rules"
    __table_args__ = (index("companion_rules", "owner_type_id"), _S)

    owner_type_id: Mapped[UUID] = mapped_column(sa.Uuid())
    companion_type_id: Mapped[UUID] = mapped_column(sa.Uuid())
    handle_template: Mapped[str] = mapped_column(sa.Text())
    required: Mapped[bool] = mapped_column(sa.Boolean())
    condition: Mapped[str | None] = mapped_column(sa.Text())
    config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    hidden_by_default: Mapped[bool] = mapped_column(sa.Boolean())


class RegionAvailabilityRow(Base):
    __tablename__ = "region_availability"
    __table_args__ = _S

    resource_type_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    region_code: Mapped[str] = mapped_column(sa.String(32), primary_key=True)
    provider_id: Mapped[str] = mapped_column(sa.String(16))
    available: Mapped[bool] = mapped_column(sa.Boolean())
    checked_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


# --- pricing and policy ----------------------------------------------------------------------


class PriceDimensionRow(IdMixin, Base):
    __tablename__ = "price_dimensions"
    __table_args__ = (index("price_dimensions", "resource_type_id"), _S)

    resource_type_id: Mapped[UUID] = mapped_column(sa.Uuid())
    dimension: Mapped[str] = mapped_column(sa.String(64))
    unit: Mapped[str] = mapped_column(sa.String(32))
    usage_formula: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    sku_filter: Mapped[dict[str, Any]] = mapped_column(JSONB)


class PriceRow(Base):
    __tablename__ = "prices"
    __table_args__ = (index("prices", "dimension_id", "region_code"), _S)

    provider_id: Mapped[str] = mapped_column(sa.String(16), primary_key=True)
    sku: Mapped[str] = mapped_column(sa.String(128), primary_key=True)
    tier_start: Mapped[Decimal] = mapped_column(sa.Numeric(), primary_key=True)
    effective_from: Mapped[date] = mapped_column(sa.Date(), primary_key=True)
    region_code: Mapped[str | None] = mapped_column(sa.String(32))
    dimension_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    unit: Mapped[str] = mapped_column(sa.String(32))
    price_micros: Mapped[int] = mapped_column(sa.BigInteger())
    effective_to: Mapped[date | None] = mapped_column(sa.Date())


class PolicyRuleRow(Base):
    __tablename__ = "policy_rules"
    __table_args__ = (index("policy_rules", "tool"), _S)

    id: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    tool: Mapped[str] = mapped_column(sa.String(32))
    provider_id: Mapped[str | None] = mapped_column(sa.String(16))
    severity: Mapped[Severity] = mapped_column(str_enum(Severity))
    title: Mapped[str] = mapped_column(sa.Text())
    description: Mapped[str | None] = mapped_column(sa.Text())
    resource_type_ids: Mapped[list[UUID]] = mapped_column(UUID_ARRAY)
    frameworks: Mapped[list[str]] = mapped_column(TEXT_ARRAY)
    fix_template: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


# --- icons -----------------------------------------------------------------------------------


class IconRow(Base):
    __tablename__ = "icons"
    __table_args__ = (
        index("icons", "key", unique=True),
        index("icons", "provider_id", "icon_set", "category"),
        index("icons", "slug"),
        _S,
    )

    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    key: Mapped[str] = mapped_column(sa.String(255))
    provider_id: Mapped[str] = mapped_column(sa.String(16))
    icon_set: Mapped[IconSet] = mapped_column(str_enum(IconSet))
    slug: Mapped[str] = mapped_column(sa.String(255))
    name: Mapped[str] = mapped_column(sa.Text())
    service_name: Mapped[str | None] = mapped_column(sa.Text())
    category: Mapped[str | None] = mapped_column(sa.String(64))
    category_name: Mapped[str | None] = mapped_column(sa.Text())
    source_prefix: Mapped[str] = mapped_column(sa.String(32))
    storage_prefix: Mapped[str] = mapped_column(sa.Text())
    release: Mapped[date] = mapped_column(sa.Date())
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class IconVariantRow(Base):
    __tablename__ = "icon_variants"
    __table_args__ = (
        index("icon_variants", "icon_id", "size", "theme", unique=True),
        index("icon_variants", "object_key", unique=True),
        _S,
    )

    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    icon_id: Mapped[UUID] = mapped_column(sa.Uuid())
    size: Mapped[int] = mapped_column(sa.SmallInteger())
    theme: Mapped[IconTheme] = mapped_column(str_enum(IconTheme))
    object_key: Mapped[str] = mapped_column(sa.Text())
    content_type: Mapped[str] = mapped_column(sa.String(64))
    bytes: Mapped[int] = mapped_column(sa.Integer())
    sha256: Mapped[str] = mapped_column(sa.String(64))
    source_path: Mapped[str] = mapped_column(sa.Text())
    uploaded_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))

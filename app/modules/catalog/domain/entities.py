"""Catalog entities (global, no tenant): the canonical taxonomy, each provider's own taxonomy,
the mappings between them, and the rules and prices that connect resources (data-layer.md).

Adding a cloud is a data load, not a schema change.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import Field

from app.modules.catalog.domain.icons import IconSet, IconTheme
from app.modules.catalog.domain.value_objects import (
    AttributeTransform,
    InjectTemplate,
    MappingFidelity,
    ProviderStatus,
    ResourceRole,
    ServiceLifecycle,
    UiHints,
    ValueType,
)
from app.shared.clock import utcnow
from app.shared.entity import Entity, Record
from app.shared.vocabulary import Intent, Severity

# --- canonical taxonomy (Octopoda's cloud-neutral view) -------------------------------------


class CanonicalCategory(Record):
    id: str  # 'compute'
    name: str
    parent_id: str | None = None
    sort_order: int = 0


class CanonicalKind(Record):
    id: str  # 'serverless_function'
    category_id: str
    name: str
    is_container: bool = False
    description: str | None = None
    icon_key: str | None = None


class CanonicalAttribute(Record):
    id: str  # 'memory_mb'
    name: str
    value_type: ValueType
    unit: str | None = None
    enum_values: list[str] | None = None


class CanonicalKindAttribute(Record):
    kind_id: str
    attribute_id: str
    required: bool = False


# --- providers, scopes, regions --------------------------------------------------------------


class CloudProvider(Record):
    id: str  # 'aws'
    name: str
    iac_namespaces: list[str]  # ['hashicorp/aws']
    status: ProviderStatus = ProviderStatus.ACTIVE


class ScopeLevelDef(Record):
    provider_id: str
    id: str  # 'account', 'region', 'resource_group'
    name: str
    depth: int
    parent_id: str | None = None
    is_billing_boundary: bool = False
    is_location: bool = False


class Region(Record):
    provider_id: str
    code: str  # 'me-central-1'
    name: str
    geography: str | None = None
    country_code: str | None = None
    zones: list[str] = []
    sovereign: bool = False


# --- provider taxonomy -----------------------------------------------------------------------


class ProviderCategory(Entity):
    provider_id: str
    slug: str
    name: str
    parent_id: UUID | None = None


class Service(Entity):
    provider_id: str
    slug: str  # 'lambda'
    name: str  # 'AWS Lambda'
    category_id: UUID | None = None
    pricing_code: str | None = None
    docs_url: str | None = None
    icon_key: str | None = None
    lifecycle: ServiceLifecycle = ServiceLifecycle.GA


class ResourceType(Entity):
    provider_id: str
    service_id: UUID
    type_key: str  # 'aws_lambda_function' (Terraform-aligned, decision D1)
    native_type: str | None = None  # 'AWS::Lambda::Function'
    display_name: str
    scope_level: str  # 'region' | 'zone' | 'global'
    role: ResourceRole = ResourceRole.PRIMARY
    is_container: bool = False
    latest_schema_version_id: UUID | None = None


class ResourceSchemaVersion(Entity):
    resource_type_id: UUID
    source: str  # 'terraform:hashicorp/aws'
    source_version: str  # '5.72.0'
    kind_version: int  # Octopoda's version of this kind's contract
    json_schema: dict[str, Any]
    defaults: dict[str, Any] = {}
    ui_hints: UiHints = Field(default_factory=UiHints)
    required_attrs: list[str] = []
    schema_hash: str
    created_at: datetime = Field(default_factory=utcnow)


class ResourceAttribute(Record):
    resource_type_id: UUID
    path: str  # 'memory_size', 'vpc_config.subnet_ids'
    value_type: ValueType
    default_value: Any = None
    sensitive: bool = False
    forces_replacement: bool = False
    canonical_attribute_id: str | None = None
    transform: AttributeTransform | None = None


# --- mappings --------------------------------------------------------------------------------


class KindMapping(Record):
    canonical_kind_id: str
    resource_type_id: UUID
    fidelity: MappingFidelity
    notes: str | None = None


class CategoryMapping(Record):
    provider_category_id: UUID
    canonical_category_id: str


# --- rules -----------------------------------------------------------------------------------


class ContainmentRule(Record):
    parent_type_id: UUID
    child_type_id: UUID
    via_attribute: str  # 'vpc_id', 'subnet_id'
    required: bool = False
    preferred_where: dict[str, Any] | None = None  # e.g. {"tier": "private"}


class ConnectionRule(Entity):
    from_kind_id: str
    to_kind_id: str
    intent: Intent


class ConnectionImplementation(Entity):
    connection_rule_id: UUID
    provider_id: str
    from_type_id: UUID | None = None
    to_type_id: UUID | None = None
    injects: InjectTemplate = Field(default_factory=InjectTemplate)
    default_actions: list[str] = []  # ['s3:PutObject']
    compiles: list[str] = []  # ['iam_statement', 'env_ref', 'sg_ingress']


class CompanionRule(Entity):
    """Supporting resources created because another exists (Lambda → role, log group, SG)."""

    owner_type_id: UUID
    companion_type_id: UUID
    handle_template: str  # '{{handle}}_role'
    required: bool = False
    condition: str | None = None  # "parent.kind == 'aws_subnet'"
    config: dict[str, Any] = {}
    hidden_by_default: bool = True


class RegionAvailability(Record):
    resource_type_id: UUID
    region_code: str
    provider_id: str
    available: bool
    checked_at: datetime


# --- pricing and policy ----------------------------------------------------------------------


class PriceDimension(Entity):
    resource_type_id: UUID
    dimension: str  # 'requests', 'gb_seconds', 'instance_hours'
    unit: str
    usage_formula: dict[str, Any] | None = None
    sku_filter: dict[str, Any]


class Price(Record):
    provider_id: str
    sku: str
    tier_start: Decimal = Decimal(0)
    effective_from: date
    region_code: str | None = None
    dimension_id: UUID | None = None
    unit: str
    price_micros: int  # USD millionths per unit
    effective_to: date | None = None


class PolicyRule(Record):
    id: str  # 'CKV_AWS_50', 'OCTO_IAM_01'
    tool: str
    provider_id: str | None = None
    severity: Severity
    title: str
    description: str | None = None
    resource_type_ids: list[UUID] = []
    frameworks: list[str] = []  # ['CIS', 'SAMA', 'NCA']
    fix_template: dict[str, Any] | None = None  # change ops that fix it


# --- icons (served from R2/CDN; referenced by key from services, kinds and ui_hints) ---------


class Icon(Record):
    """A logical icon (e.g. Amazon EC2). Ids are deterministic (uuid5 of ``key``) so references
    survive re-syncs and match across environments. The URL is never stored: clients get
    ``<ASSETS_CDN_BASE_URL>/<variant.object_key>``."""

    id: UUID
    key: str  # 'aws/service/compute/amazon-ec2'
    provider_id: str
    icon_set: IconSet
    slug: str  # 'amazon-ec2'
    name: str  # 'Amazon EC2'
    service_name: str | None = None  # resources: 'AWS Lambda'
    category: str | None = None  # 'compute'
    category_name: str | None = None  # 'Compute'
    source_prefix: str  # AWS naming prefix: 'Arch' | 'Res' | 'Arch-Category' | 'Group'
    storage_prefix: str  # 'icons/aws/2026-07-31/service/compute/amazon-ec2/'
    release: date
    updated_at: datetime = Field(default_factory=utcnow)


class IconVariant(Record):
    """One stored file of an icon: a size and theme."""

    id: UUID
    icon_id: UUID
    size: int  # 16 | 32 | 48 | 64
    theme: IconTheme = IconTheme.DEFAULT
    object_key: str  # R2 object key
    content_type: str = "image/svg+xml"
    bytes: int
    sha256: str
    source_path: str
    uploaded_at: datetime = Field(default_factory=utcnow)

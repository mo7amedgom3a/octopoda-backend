"""Pydantic request/response schemas (API contract, exported to OpenAPI)."""

from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.modules.cost.domain.estimate import CostEstimate, CostLine
from app.modules.cost.domain.inputs import ConnectionSpec, CostInput, ServiceSpec
from app.modules.cost.domain.value_objects import UsageProfile, UsageProfileName
from app.shared.vocabulary import Intent, Provider

MAX_SERVICES = 2_000
MAX_CONNECTIONS = 10_000


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


def micros_to_cents(micros: int) -> int:
    return (micros + 5_000) // 10_000


# --- requests ----------------------------------------------------------------------------------


class ServiceIn(ApiModel):
    id: str = Field(min_length=1, max_length=128, description="Caller-chosen id, unique per request")
    type: str = Field(
        min_length=1, max_length=128, description="Terraform type key, e.g. aws_lambda_function"
    )
    name: str = Field(default="", max_length=255)
    region: str | None = Field(default=None, max_length=32)
    parent_id: str | None = Field(default=None, description="Containing service (vpc > subnet > service)")
    owner_id: str | None = Field(default=None, description="Owning service (a Lambda owns its log group)")
    config: dict[str, Any] = Field(default_factory=dict, description="Terraform attributes")
    usage: dict[str, Any] = Field(default_factory=dict, description="Per-service usage overrides")

    def to_domain(self) -> ServiceSpec:
        return ServiceSpec(
            id=self.id,
            type_key=self.type,
            name=self.name,
            region=self.region,
            parent_id=self.parent_id,
            owner_id=self.owner_id,
            config=self.config,
            usage=self.usage,
        )


class ConnectionIn(ApiModel):
    id: str | None = None
    from_id: str = Field(min_length=1, max_length=128)
    to_id: str = Field(min_length=1, max_length=128)
    intent: Intent = Intent.ROUTES_TO
    gb_per_month: Decimal | None = Field(default=None, ge=0)

    def to_domain(self) -> ConnectionSpec:
        return ConnectionSpec(
            id=self.id,
            from_id=self.from_id,
            to_id=self.to_id,
            intent=self.intent,
            gb_per_month=self.gb_per_month,
        )


class BedrockModelOut(ApiModel):
    id: str
    label: str
    input_per_million: float
    output_per_million: float


class EstimateIn(ApiModel):
    provider: Provider = Provider.AWS
    default_region: str = Field(min_length=1, max_length=32, examples=["us-east-1"])
    profile: UsageProfileName = UsageProfileName.GROWTH
    usage_overrides: dict[str, Any] = Field(
        default_factory=dict, description="Usage keys applied to every service (e.g. requests_per_month)"
    )
    services: list[ServiceIn] = Field(min_length=1, max_length=MAX_SERVICES)
    connections: list[ConnectionIn] = Field(default_factory=list, max_length=MAX_CONNECTIONS)

    def to_domain(self) -> CostInput:
        return CostInput(
            services=tuple(s.to_domain() for s in self.services),
            connections=tuple(c.to_domain() for c in self.connections),
            default_region=self.default_region,
            provider=self.provider,
            profile=self.profile,
            usage_overrides=self.usage_overrides,
        )


class ArchitectureEstimateIn(ApiModel):
    profile: UsageProfileName = UsageProfileName.GROWTH
    region: str | None = Field(
        default=None, max_length=32, description="Defaults to the architecture's region"
    )
    usage_overrides: dict[str, Any] = Field(default_factory=dict)
    service_usage: dict[str, dict[str, Any]] = Field(
        default_factory=dict, description="Usage overrides keyed by component id (cmp_…) or handle"
    )


# --- responses ---------------------------------------------------------------------------------


class CostLineOut(ApiModel):
    service_id: str
    label: str
    category: str
    monthly_cents: int
    monthly_micros: int
    quantity: float
    unit: str
    unit_price: float
    formula: str
    is_hidden: bool
    hint: str | None = None
    sku: str | None = None
    rule: str | None = None

    @classmethod
    def of(cls, line: CostLine) -> "CostLineOut":
        return cls(
            service_id=line.service_id,
            label=line.label,
            category=line.category.value,
            monthly_cents=micros_to_cents(line.monthly_micros),
            monthly_micros=line.monthly_micros,
            quantity=float(line.quantity),
            unit=line.unit,
            unit_price=float(line.unit_price),
            formula=line.formula,
            is_hidden=line.is_hidden,
            hint=line.hint,
            sku=line.sku_code,
            rule=line.rule,
        )


class UnpricedOut(ApiModel):
    service_id: str
    type: str
    reason: str


class EstimateOut(ApiModel):
    currency: str
    region: str
    profile: str
    price_book_version: str
    total_monthly_cents: int
    hidden_monthly_cents: int
    totals_by_category: dict[str, int] = Field(description="Cents per category")
    totals_by_service: dict[str, int] = Field(description="Cents per service id")
    lines: list[CostLineOut]
    unpriced: list[UnpricedOut]
    assumptions: list[str]
    hints: list[str]

    @classmethod
    def of(cls, estimate: CostEstimate) -> "EstimateOut":
        return cls(
            currency=estimate.currency,
            region=estimate.region,
            profile=estimate.profile,
            price_book_version=estimate.price_book_version,
            total_monthly_cents=micros_to_cents(estimate.total_micros),
            hidden_monthly_cents=micros_to_cents(estimate.hidden_total_micros),
            totals_by_category={k: micros_to_cents(v) for k, v in estimate.totals_by_category.items()},
            totals_by_service={k: micros_to_cents(v) for k, v in estimate.totals_by_service.items()},
            lines=[CostLineOut.of(line) for line in estimate.lines],
            unpriced=[
                UnpricedOut(service_id=u.service_id, type=u.type_key, reason=u.reason)
                for u in estimate.unpriced
            ],
            assumptions=list(estimate.assumptions),
            hints=list(estimate.hints),
        )


class UsageProfileOut(ApiModel):
    name: str
    label: str
    requests_per_month: int
    storage_gb: int
    egress_gb: int
    edge_gb: int

    @classmethod
    def of(cls, profile: UsageProfile) -> "UsageProfileOut":
        return cls(
            name=profile.name.value,
            label=profile.label,
            requests_per_month=int(profile.requests_per_month),
            storage_gb=int(profile.storage_gb),
            egress_gb=int(profile.egress_gb),
            edge_gb=int(profile.edge_gb),
        )

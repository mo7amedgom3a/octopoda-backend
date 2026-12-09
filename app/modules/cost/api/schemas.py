"""Pydantic request/response schemas (API contract, exported to OpenAPI)."""

from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.modules.cost.application.levers import LeverKind, LeverState
from app.modules.cost.application.scenario import (
    DEFAULT_RANGE,
    DEFAULT_TORNADO,
    MAX_SENSITIVITY,
    ScenarioResult,
)
from app.modules.cost.application.scenario_changes import ScenarioChanges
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
    profile: UsageProfileName | None = Field(
        default=None, description="Defaults to the architecture's saved usage profile (else growth)"
    )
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


# --- cost scenarios (what-if levers) -----------------------------------------------------------

LeverValue = str | int | float | bool


class ScenarioChangesIn(ApiModel):
    services: dict[str, dict[str, LeverValue]] = Field(
        default_factory=dict, description="Lever values keyed by component id (cmp_…) or handle"
    )
    global_: dict[str, LeverValue] = Field(
        default_factory=dict, alias="global", description="Workload levers (requestsPerMonth…)"
    )

    def to_domain(self) -> ScenarioChanges:
        return ScenarioChanges(services=self.services, global_=self.global_)


class SensitivityIn(ApiModel):
    service_id: str | None = Field(
        default=None, description="Component id or handle; omit for a workload lever"
    )
    lever: str = Field(max_length=64)


class CostScenarioIn(ApiModel):
    profile: UsageProfileName | None = None
    region: str | None = Field(default=None, max_length=32)
    changes: ScenarioChangesIn = Field(default_factory=ScenarioChangesIn)
    sensitivity: list[SensitivityIn] = Field(default_factory=list, max_length=MAX_SENSITIVITY)
    tornado: bool = False
    tornado_limit: int = Field(default=DEFAULT_TORNADO, ge=1, le=25)
    range: bool = False
    range_factors: tuple[float, float] = Field(
        default=(float(DEFAULT_RANGE[0]), float(DEFAULT_RANGE[1])),
        description="Workload multipliers for the low and high band",
    )

    def factors(self) -> tuple[Decimal, Decimal]:
        low, high = sorted(self.range_factors)
        return Decimal(str(max(low, 0.01))), Decimal(str(min(max(high, 0.01), 100)))


def _float(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


class LeverOptionOut(ApiModel):
    value: str
    unit_price: float | None = None


class LeverOut(ApiModel):
    key: str
    label: str
    kind: str
    source: str
    unit: str
    current: Any
    is_set: bool = Field(description="False when the value is the handler's or profile's default")
    default: Any
    min: float | None = None
    max: float | None = None
    step: float | None = None
    log_scale: bool
    options: list[LeverOptionOut] = Field(default_factory=list)

    @classmethod
    def of(cls, state: LeverState) -> "LeverOut":
        lever = state.lever
        options = state.ordered_values() if lever.kind == LeverKind.ENUM else []
        prices = {option.value: option.unit_price for option in state.options}
        return cls(
            key=lever.key,
            label=lever.label,
            kind=lever.kind.value,
            source=lever.source.value,
            unit=lever.unit,
            current=state.current,
            is_set=state.is_set,
            default=lever.default,
            min=float(lever.minimum) if lever.minimum is not None else None,
            max=float(lever.maximum) if lever.maximum is not None else None,
            step=float(lever.step) if lever.step is not None else None,
            log_scale=lever.log_scale,
            options=[
                LeverOptionOut(value=str(value), unit_price=_float(prices.get(value))) for value in options
            ],
        )


class ServiceLeversOut(ApiModel):
    service_id: str
    handle: str
    name: str
    type: str
    baseline_cents: int
    scenario_cents: int
    levers: list[LeverOut]


class SensitivityPointOut(ApiModel):
    value: Any
    total_cents: int
    service_cents: int


class SensitivityOut(ApiModel):
    service_id: str | None
    lever: str
    current: Any
    points: list[SensitivityPointOut]


class TornadoOut(ApiModel):
    service_id: str | None
    lever: str
    label: str
    low_value: Any
    high_value: Any
    low_cents: int
    high_cents: int
    swing_cents: int


class RangeServiceOut(ApiModel):
    low_cents: int
    expected_cents: int
    high_cents: int


class RangeOut(ApiModel):
    low_factor: float
    high_factor: float
    low_cents: int
    expected_cents: int
    high_cents: int
    by_service: dict[str, RangeServiceOut]


class CostScenarioOut(ApiModel):
    baseline: EstimateOut
    scenario: EstimateOut
    delta_cents: int
    delta_by_service: dict[str, int] = Field(description="Scenario minus baseline, cents per service id")
    services: list[ServiceLeversOut] = Field(description="Priced services that have levers, costliest first")
    global_levers: list[LeverOut]
    sensitivity: list[SensitivityOut]
    tornado: list[TornadoOut]
    range: RangeOut | None = None

    @classmethod
    def of(cls, result: ScenarioResult) -> "CostScenarioOut":
        base = result.baseline.totals_by_service
        scen = result.scenario.totals_by_service
        ids = sorted(set(base) | set(scen))
        services = sorted(
            (
                ServiceLeversOut(
                    service_id=service.id,
                    handle=service.handle or service.name,
                    name=service.name,
                    type=service.type_key,
                    baseline_cents=micros_to_cents(base.get(service.id, 0)),
                    scenario_cents=micros_to_cents(scen.get(service.id, 0)),
                    levers=[LeverOut.of(state) for state in result.levers[service.id]],
                )
                for service in result.services
                if service.id in result.levers
            ),
            key=lambda item: (-item.scenario_cents, item.handle),
        )
        cost_range = None
        if result.range is not None:
            low, high = result.range.low.totals_by_service, result.range.high.totals_by_service
            cost_range = RangeOut(
                low_factor=float(result.range.low_factor),
                high_factor=float(result.range.high_factor),
                low_cents=micros_to_cents(result.range.low.total_micros),
                expected_cents=micros_to_cents(result.scenario.total_micros),
                high_cents=micros_to_cents(result.range.high.total_micros),
                by_service={
                    key: RangeServiceOut(
                        low_cents=micros_to_cents(low.get(key, 0)),
                        expected_cents=micros_to_cents(scen.get(key, 0)),
                        high_cents=micros_to_cents(high.get(key, 0)),
                    )
                    for key in sorted(set(low) | set(scen) | set(high))
                },
            )
        return cls(
            baseline=EstimateOut.of(result.baseline),
            scenario=EstimateOut.of(result.scenario),
            delta_cents=micros_to_cents(result.scenario.total_micros - result.baseline.total_micros),
            delta_by_service={key: micros_to_cents(scen.get(key, 0) - base.get(key, 0)) for key in ids},
            services=services,
            global_levers=[LeverOut.of(state) for state in result.global_levers],
            sensitivity=[
                SensitivityOut(
                    service_id=item.service_id or None,
                    lever=item.lever,
                    current=item.current,
                    points=[
                        SensitivityPointOut(
                            value=point.value,
                            total_cents=micros_to_cents(point.total_micros),
                            service_cents=micros_to_cents(point.service_micros),
                        )
                        for point in item.points
                    ],
                )
                for item in result.sensitivity
            ],
            tornado=[
                TornadoOut(
                    service_id=bar.service_id or None,
                    lever=bar.lever,
                    label=bar.label,
                    low_value=bar.low_value,
                    high_value=bar.high_value,
                    low_cents=micros_to_cents(bar.low_micros),
                    high_cents=micros_to_cents(bar.high_micros),
                    swing_cents=micros_to_cents(bar.swing),
                )
                for bar in result.tornado
            ],
            range=cost_range,
        )


class ApplyScenarioIn(ApiModel):
    profile: UsageProfileName | None = Field(
        default=None, description="Also save this profile as the architecture's usage profile"
    )
    region: str | None = Field(default=None, max_length=32)
    changes: ScenarioChangesIn
    title: str | None = Field(default=None, max_length=200)


class ApplyScenarioOut(ApiModel):
    assumptions_saved: bool = Field(description="Usage levers were saved as the architecture's assumptions")
    proposal_id: str | None = Field(default=None, description="Proposal for the config levers (prp_…)")
    change_set_id: str | None = None

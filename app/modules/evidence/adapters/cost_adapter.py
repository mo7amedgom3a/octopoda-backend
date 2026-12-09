"""``Pricer`` over the in-house cost module.

The cost engine is pure and offline once its SKUs are loaded; evidence only converts a version
snapshot into its input shape and maps the result back. No Infracost, no pricing API call.

The architecture's saved usage assumptions (profile, workload, per-component usage applied from a
cost scenario) are used too, so a stored snapshot prices the same workload as the live estimate.
"""

from decimal import Decimal, InvalidOperation
from typing import Any

from app.core.ids import IdPrefix, encode
from app.modules.cost.ports.inbound import (
    ConnectionSpec,
    CostInput,
    CostPort,
    ServiceSpec,
    UsageAssumptions,
    UsageProfileName,
)
from app.modules.evidence.ports.outbound import (
    PricedEstimate,
    PricedLine,
    UnpricedService,
    VersionGraph,
)
from app.shared.vocabulary import Intent, Provider

DEFAULT_PROFILE = UsageProfileName.GROWTH


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _intent(value: str) -> Intent:
    try:
        return Intent(value)
    except ValueError:
        return Intent.ROUTES_TO


def cost_input(
    graph: VersionGraph,
    *,
    provider: Provider,
    region: str,
    assumptions: UsageAssumptions | None = None,
) -> CostInput:
    """Version snapshot → engine input. Ids stay UUID strings so lines map straight back."""
    known = {component.id for component in graph.components}
    usage = assumptions.service_usage if assumptions else {}
    services = tuple(
        ServiceSpec(
            id=str(component.id),
            type_key=component.kind,
            name=component.name or component.handle,
            parent_id=str(component.parent_id) if component.parent_id in known else None,
            owner_id=str(component.owner_id) if component.owner_id in known else None,
            config=dict(component.overrides),
            usage=dict(usage.get(encode(IdPrefix.COMPONENT, component.id)) or {}),
        )
        for component in graph.components
    )
    connections = tuple(
        ConnectionSpec(
            id=str(connection.id),
            from_id=str(connection.from_id),
            to_id=str(connection.to_id),
            intent=_intent(connection.intent),
            gb_per_month=_decimal(connection.config.get("gbPerMonth", connection.config.get("gb_per_month"))),
        )
        for connection in graph.connections
        if connection.from_id in known and connection.to_id in known
    )
    return CostInput(
        services=services,
        connections=connections,
        default_region=region,
        provider=provider,
        profile=assumptions.profile if assumptions else DEFAULT_PROFILE,
        usage_overrides=dict(assumptions.usage_overrides) if assumptions else {},
    )


class CostPricer:
    def __init__(self, cost: CostPort) -> None:
        self._cost = cost

    async def estimate(self, graph: VersionGraph, *, provider: Provider, region: str) -> PricedEstimate:
        assumptions = await self._cost.usage_assumptions(graph.architecture_id)
        result = await self._cost.estimate(
            cost_input(graph, provider=provider, region=region, assumptions=assumptions)
        )
        return PricedEstimate(
            lines=tuple(
                PricedLine(
                    service_id=line.service_id,
                    label=line.label,
                    category=line.category.value,
                    monthly_micros=line.monthly_micros,
                    quantity=line.quantity,
                    unit=line.unit,
                    unit_price=line.unit_price,
                    formula=line.formula,
                    is_hidden=line.is_hidden,
                    hint=line.hint,
                    sku=line.sku_code,
                    rule=line.rule,
                )
                for line in result.lines
            ),
            unpriced=tuple(
                UnpricedService(
                    service_id=item.service_id,
                    type_key=item.type_key,
                    reason=item.reason,
                )
                for item in result.unpriced
            ),
            assumptions=result.assumptions,
            currency=result.currency,
            region=result.region,
            profile=result.profile,
            price_book_version=result.price_book_version,
            price_date=result.price_date,
            hidden_total_micros=result.hidden_total_micros,
            hints=result.hints,
        )


__all__ = ["CostPricer", "PricedEstimate", "cost_input"]

"""Cross-AZ data transfer: $/GB charged on *both* sides of a connection between two AZs."""

from decimal import Decimal

from app.modules.cost.application import kinds
from app.modules.cost.application.scope import PricingScope
from app.modules.cost.domain.value_objects import CostCategory

RULE = "cross_az"
# Regional services have no AZ; ALB → target traffic across zones is not billed.
_SKIP_SOURCES = frozenset({kinds.LOAD_BALANCER})


def cross_az_transfer(scope: PricingScope) -> None:
    graph = scope.graph
    zoned = False
    for conn in graph.connections:
        source, target = graph.get(conn.from_id), graph.get(conn.to_id)
        if source is None or target is None:
            continue
        if source.type_key in _SKIP_SOURCES:
            continue
        if kinds.REGIONAL_ENDPOINT_SERVICES & {source.type_key, target.type_key}:
            continue
        zone_a, zone_b = graph.availability_zone(source), graph.availability_zone(target)
        if zone_a and zone_b:
            zoned = True
        if not zone_a or not zone_b or zone_a == zone_b:
            continue
        scope.charge(
            source,
            label=(
                f"Cross-AZ transfer: {source.name or source.id} ({zone_a}) ↔ "
                f"{target.name or target.id} ({zone_b})"
            ),
            category=CostCategory.NETWORK,
            service_code="AWSDataTransfer",
            sku_code="inter_az",
            quantity=scope.edge_gb(conn),
            multiplier=Decimal(2),
            hidden=True,
            hint=(
                "Inter-AZ traffic is billed out and in; keep chatty tiers in one AZ or use AZ-aware routing."
            ),
            rule=RULE,
            explain=lambda f: f"{f} (billed on both sides)",
        )
    if graph.connections and not zoned:
        scope.assume(
            "Availability zones are unknown for connected services; cross-AZ transfer is not estimated. "
            "Place services in subnets with availability_zone set to include it."
        )

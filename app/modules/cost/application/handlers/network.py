"""Load balancers and NAT gateways (rate cards: ``AWSELB``, ``AmazonVPC``).

NAT data processing and public IPv4 charges are hidden-cost rules, not part of the handler.
"""

from decimal import Decimal

from app.modules.cost.application.handlers.base import config_str
from app.modules.cost.application.scope import PricingScope, fmt_qty
from app.modules.cost.domain.inputs import ServiceSpec
from app.modules.cost.domain.value_objects import HOURS_PER_MONTH, CostCategory

ELB = "AWSELB"
VPC = "AmazonVPC"
SECONDS_PER_MONTH = HOURS_PER_MONTH * 3600
# One LCU covers 25 new connections/s (ALB) or 800 (NLB), and 1 GB processed per hour.
_NEW_CONNECTIONS_PER_LCU = {"alb": Decimal(25), "nlb": Decimal(800)}


def lb_family(service: ServiceSpec) -> str | None:
    kind = config_str(service, "load_balancer_type", "application")
    return {"application": "alb", "network": "nlb"}.get(kind)


def lb_processed_gb(service: ServiceSpec, scope: PricingScope) -> Decimal:
    usage = scope.usage(service)
    if usage.has("processed_gb"):
        return usage.dec("processed_gb")
    edges = scope.graph.outgoing(service.id)
    if edges:
        return sum((scope.edge_gb(conn) for conn in edges), Decimal(0))
    return usage.dec("egress_gb")


def price_load_balancer(service: ServiceSpec, scope: PricingScope) -> None:
    family = lb_family(service)
    if family is None:
        scope.gap(
            service, f"load_balancer_type '{service.config.get('load_balancer_type')}' is not priced yet"
        )
        return
    usage = scope.usage(service)
    hours = usage.dec("hours_per_month", HOURS_PER_MONTH)
    name = "ALB" if family == "alb" else "NLB"
    scope.charge(
        service,
        label=f"{name} hours",
        category=CostCategory.NETWORK,
        service_code=ELB,
        sku_code=f"{family}.hours",
        quantity=hours,
    )
    rps = usage.dec("requests_per_month") / SECONDS_PER_MONTH
    gb_per_hour = lb_processed_gb(service, scope) / HOURS_PER_MONTH
    lcu = max(rps / _NEW_CONNECTIONS_PER_LCU[family], gb_per_hour)
    if usage.has("lcu"):
        lcu = usage.dec("lcu")
    scope.charge(
        service,
        label=f"{name} capacity units ({'LCU' if family == 'alb' else 'NLCU'})",
        category=CostCategory.NETWORK,
        service_code=ELB,
        sku_code=f"{family}.lcu",
        quantity=lcu * hours,
        explain=lambda f: f"{fmt_qty(lcu)} avg units x {fmt_qty(hours)} h → {f}",
    )


def price_nat_gateway(service: ServiceSpec, scope: PricingScope) -> None:
    hours = scope.usage(service).dec("hours_per_month", HOURS_PER_MONTH)
    scope.charge(
        service,
        label="NAT Gateway hours",
        category=CostCategory.NETWORK,
        service_code=VPC,
        sku_code="nat.hours",
        quantity=hours,
    )


def price_vpc_endpoint(service: ServiceSpec, scope: PricingScope) -> None:
    """Gateway endpoints (S3/DynamoDB) are free; interface endpoints bill per AZ-hour."""
    if config_str(service, "vpc_endpoint_type", "Gateway") == "Gateway":
        return
    subnets = service.config.get("subnet_ids")
    zones = Decimal(len(subnets)) if isinstance(subnets, list) and subnets else Decimal(2)
    scope.charge(
        service,
        label="Interface endpoint hours",
        category=CostCategory.NETWORK,
        service_code=VPC,
        sku_code="endpoint.interface.hours",
        quantity=HOURS_PER_MONTH,
        multiplier=zones,
        explain=lambda f: f"{f} AZs",
    )

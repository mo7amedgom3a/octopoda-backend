"""Public IPv4 addresses: AWS bills every in-use public IPv4 address per hour (since Feb 2024)."""

from decimal import Decimal

from app.modules.cost.application import kinds
from app.modules.cost.application.handlers.base import config_bool
from app.modules.cost.application.scope import PricingScope
from app.modules.cost.domain.inputs import ServiceSpec
from app.modules.cost.domain.value_objects import HOURS_PER_MONTH, CostCategory

RULE = "public_ipv4"
HINT = (
    "Each public IPv4 address costs about $3.65/month; "
    "prefer IPv6, private subnets, or fewer public endpoints."
)
_DEFAULT_LB_ZONES = 2


def _address_count(scope: PricingScope, service: ServiceSpec) -> Decimal:  # noqa: PLR0911
    graph = scope.graph
    if service.type_key == kinds.EIP:
        return Decimal(1)
    if service.type_key == kinds.NAT_GATEWAY:
        # A NAT's address is normally its own aws_eip; only count it here when none is modelled.
        return Decimal(0) if graph.of_type(kinds.EIP) else Decimal(1)
    if service.type_key == kinds.LOAD_BALANCER:
        if config_bool(service, "internal") or service.config.get("load_balancer_type") == "network":
            return Decimal(0)
        subnets = service.config.get("subnets")
        if isinstance(subnets, list) and subnets:
            return Decimal(len(subnets))
        scope.assume(f"Internet-facing load balancers span {_DEFAULT_LB_ZONES} AZs (one public IPv4 each).")
        return Decimal(_DEFAULT_LB_ZONES)
    if service.type_key == kinds.INSTANCE:
        public = config_bool(service, "associate_public_ip_address")
        if not public and graph.subnet_tier(service) == "public":
            subnet = graph.subnet_of(service)
            public = subnet is not None and config_bool(subnet, "map_public_ip_on_launch")
        return Decimal(str(scope.usage(service).dec("count", 1))) if public else Decimal(0)
    return Decimal(0)


def public_ipv4(scope: PricingScope) -> None:
    for service in scope.graph.input.services:
        count = _address_count(scope, service)
        if count <= 0:
            continue
        scope.charge(
            service,
            label=f"Public IPv4 address{'es' if count > 1 else ''} ({count})",
            category=CostCategory.NETWORK,
            service_code="AmazonVPC",
            sku_code="public_ipv4.hours",
            quantity=HOURS_PER_MONTH,
            multiplier=count,
            hidden=True,
            hint=HINT,
            rule=RULE,
        )

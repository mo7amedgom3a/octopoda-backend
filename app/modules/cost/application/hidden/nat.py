"""NAT gateway traps: per-GB data processing on traffic leaving private subnets, and idle NATs."""

from app.modules.cost.application import kinds
from app.modules.cost.application.graph_context import GraphContext
from app.modules.cost.application.handlers.base import config_str
from app.modules.cost.application.scope import PricingScope
from app.modules.cost.domain.inputs import ConnectionSpec, ServiceSpec
from app.modules.cost.domain.value_objects import CostCategory
from app.shared.vocabulary import Intent

RULE_PROCESSING = "nat_processing"
RULE_IDLE = "nat_idle"
_INFRA = frozenset({kinds.VPC, kinds.SUBNET, kinds.NAT_GATEWAY, kinds.VPC_ENDPOINT, kinds.EIP})


def _has_gateway_endpoint(graph: GraphContext, service: ServiceSpec, token: str) -> bool:
    for endpoint in graph.of_type(kinds.VPC_ENDPOINT):
        if config_str(endpoint, "vpc_endpoint_type", "Gateway") != "Gateway":
            continue
        name = config_str(endpoint, "service_name", "").lower()
        if (name.endswith(f".{token}") or name == token) and graph.same_vpc(endpoint, service):
            return True
    return False


def _leaves_vpc(graph: GraphContext, conn: ConnectionSpec, target: ServiceSpec) -> bool:
    return (
        conn.intent == Intent.EGRESS_TO
        or target.type_key in kinds.REGIONAL_ENDPOINT_SERVICES
        or graph.is_external(target)
    )


def _consumers(graph: GraphContext, nat: ServiceSpec) -> list[ServiceSpec]:
    return [
        s
        for s in graph.input.services
        if s.type_key not in _INFRA and graph.in_private_subnet(s) and graph.same_vpc(s, nat)
    ]


def nat_processing(scope: PricingScope) -> None:
    graph = scope.graph
    nats = graph.of_type(kinds.NAT_GATEWAY)
    if not nats:
        return
    for nat in nats:
        if not _consumers(graph, nat):
            scope.note(
                nat,
                "NAT Gateway has no private-subnet consumers",
                CostCategory.NETWORK,
                hint=(
                    "Nothing in a private subnet of this VPC uses the NAT gateway; "
                    "remove it to save its hourly charge."
                ),
                rule=RULE_IDLE,
            )
    for service in graph.input.services:
        if service.type_key in _INFRA or not graph.in_private_subnet(service):
            continue
        gateway_for = next((n for n in nats if graph.same_vpc(n, service)), None)
        if gateway_for is None:
            continue
        for conn in graph.outgoing(service.id):
            target = graph.get(conn.to_id)
            if target is None or not _leaves_vpc(graph, conn, target):
                continue
            gateway = kinds.GATEWAY_ENDPOINT_SERVICES.get(target.type_key)
            if gateway and _has_gateway_endpoint(graph, service, gateway):
                continue
            if gateway:
                hint = (
                    f"Add a {gateway.upper()} gateway VPC endpoint (free) so this traffic bypasses "
                    "the NAT gateway's per-GB processing fee."
                )
            elif target.type_key in kinds.REGIONAL_ENDPOINT_SERVICES:
                hint = "An interface VPC endpoint is cheaper than NAT processing at high volume."
            else:
                hint = None
            scope.charge(
                gateway_for,
                label=f"NAT data processing: {service.name or service.id} → {target.name or target.id}",
                category=CostCategory.NETWORK,
                service_code="AmazonVPC",
                sku_code="nat.bytes",
                quantity=scope.edge_gb(conn),
                region=graph.region_of(gateway_for),
                hidden=True,
                hint=hint,
                rule=RULE_PROCESSING,
            )

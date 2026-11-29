"""Internet egress: tiered per-GB data transfer out, pooled across the whole architecture.

Sources, in order: connections to the internet (``egress_to`` or an external target), services
with their own ``egress_gb`` usage, otherwise the profile's egress split across internet-facing
entry points (internet-facing load balancers, instances in public subnets).
"""

from decimal import Decimal

from app.modules.cost.application import kinds
from app.modules.cost.application.handlers.base import config_bool
from app.modules.cost.application.scope import PricingScope
from app.modules.cost.domain.inputs import ServiceSpec
from app.modules.cost.domain.value_objects import CostCategory
from app.shared.vocabulary import Intent

RULE = "internet_egress"
FREE_EGRESS_GB = Decimal(100)  # AWS: 100 GB/month to the internet free, aggregated globally
HINT = (
    "Serve public traffic through CloudFront: AWS origin → CloudFront transfer is free and CloudFront "
    "includes 1 TB/month of egress at no charge."
)


def _entry_points(scope: PricingScope) -> list[ServiceSpec]:
    graph = scope.graph
    entries = [s for s in graph.of_type(kinds.LOAD_BALANCER) if not config_bool(s, "internal", default=False)]
    if not entries:
        entries = [s for s in graph.of_type(kinds.INSTANCE) if graph.subnet_tier(s) == "public"]
    return entries


def internet_egress(scope: PricingScope) -> None:
    graph = scope.graph
    allocations: dict[str, tuple[ServiceSpec, Decimal]] = {}

    def add(service: ServiceSpec, gb: Decimal) -> None:
        current = allocations.get(service.id, (service, Decimal(0)))[1]
        allocations[service.id] = (service, current + gb)

    for conn in graph.connections:
        source, target = graph.get(conn.from_id), graph.get(conn.to_id)
        if source is None or target is None:
            continue
        if conn.intent == Intent.EGRESS_TO or graph.is_external(target):
            add(source, scope.edge_gb(conn))
    for service in graph.input.services:
        if "egress_gb" in service.usage:
            add(service, scope.usage(service).dec("egress_gb"))
    if not allocations:
        entries = _entry_points(scope)
        if not entries:
            scope.assume(
                "No internet-facing entry point (public load balancer, egress connection, or "
                "service egress_gb) was found; internet egress is not estimated."
            )
            return
        total = scope.usage(entries[0]).dec("egress_gb")
        scope.assume(
            "Profile egress is split evenly across internet-facing entry points: "
            + ", ".join(e.name or e.id for e in entries)
            + "."
        )
        for entry in entries:
            add(entry, total / len(entries))
    first = next(iter(allocations.values()))[0]
    free = FREE_EGRESS_GB if scope.usage(first).flag("free_tier", True) else Decimal(0)
    scope.charge_pooled(
        list(allocations.values()),
        label="Internet data transfer out",
        category=CostCategory.NETWORK,
        service_code="AWSDataTransfer",
        sku_code="internet.out",
        region=graph.input.default_region,
        hint=HINT,
        rule=RULE,
        free_allowance=free,
    )

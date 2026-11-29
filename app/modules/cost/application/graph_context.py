"""Graph view over the input: placement (VPC / subnet tier / AZ), edges and ownership.

Placement is read from containment first (``parent_id`` chain: vpc > subnet > service). A plain
service list without parents can state it directly in ``config``: ``subnet_tier``
(``public``/``private``), ``availability_zone`` and ``vpc_id``.
"""

from collections import defaultdict

from app.modules.cost.application import kinds
from app.modules.cost.domain.inputs import ConnectionSpec, CostInput, ServiceSpec

_MAX_DEPTH = 32


class GraphContext:
    def __init__(self, data: CostInput) -> None:
        self.input = data
        self.services: dict[str, ServiceSpec] = {s.id: s for s in data.services}
        self.connections: tuple[ConnectionSpec, ...] = data.connections
        self._out: dict[str, list[ConnectionSpec]] = defaultdict(list)
        self._in: dict[str, list[ConnectionSpec]] = defaultdict(list)
        self._owned: dict[str, list[ServiceSpec]] = defaultdict(list)
        for conn in data.connections:
            self._out[conn.from_id].append(conn)
            self._in[conn.to_id].append(conn)
        for service in data.services:
            if service.owner_id:
                self._owned[service.owner_id].append(service)

    # --- lookups ------------------------------------------------------------------------------

    def get(self, service_id: str) -> ServiceSpec | None:
        return self.services.get(service_id)

    def of_type(self, *type_keys: str) -> list[ServiceSpec]:
        return [s for s in self.input.services if s.type_key in type_keys]

    def outgoing(self, service_id: str) -> list[ConnectionSpec]:
        return self._out.get(service_id, [])

    def incoming(self, service_id: str) -> list[ConnectionSpec]:
        return self._in.get(service_id, [])

    def owned_by(self, service_id: str) -> list[ServiceSpec]:
        return self._owned.get(service_id, [])

    def region_of(self, service: ServiceSpec) -> str:
        return service.region or self.input.default_region

    # --- placement ----------------------------------------------------------------------------

    def ancestor(self, service: ServiceSpec, type_key: str) -> ServiceSpec | None:
        current = self.services.get(service.parent_id) if service.parent_id else None
        for _ in range(_MAX_DEPTH):
            if current is None:
                return None
            if current.type_key == type_key:
                return current
            current = self.services.get(current.parent_id) if current.parent_id else None
        return None

    def subnet_of(self, service: ServiceSpec) -> ServiceSpec | None:
        return service if service.type_key == kinds.SUBNET else self.ancestor(service, kinds.SUBNET)

    def subnet_tier(self, service: ServiceSpec) -> str | None:
        explicit = service.config.get("subnet_tier")
        if explicit in {"public", "private"}:
            return str(explicit)
        subnet = self.subnet_of(service)
        if subnet is None:
            return None
        tier = subnet.config.get("tier")
        if tier in {"public", "private"}:
            return str(tier)
        return "public" if subnet.config.get("map_public_ip_on_launch") is True else "private"

    def availability_zone(self, service: ServiceSpec) -> str | None:
        explicit = service.config.get("availability_zone")
        if isinstance(explicit, str) and explicit:
            return explicit
        subnet = self.subnet_of(service)
        if subnet is not None:
            zone = subnet.config.get("availability_zone")
            if isinstance(zone, str) and zone:
                return zone
        return None

    def vpc_of(self, service: ServiceSpec) -> str | None:
        explicit = service.config.get("vpc_id")
        if isinstance(explicit, str) and explicit in self.services:
            return explicit
        if service.type_key == kinds.VPC:
            return service.id
        vpc = self.ancestor(service, kinds.VPC)
        return vpc.id if vpc else None

    def in_private_subnet(self, service: ServiceSpec) -> bool:
        return self.subnet_tier(service) == "private"

    def same_vpc(self, a: ServiceSpec, b: ServiceSpec) -> bool:
        """Unknown VPC on either side counts as the same VPC (a flat list has one network)."""
        vpc_a, vpc_b = self.vpc_of(a), self.vpc_of(b)
        return vpc_a is None or vpc_b is None or vpc_a == vpc_b

    def is_external(self, service: ServiceSpec) -> bool:
        return service.type_key in kinds.EXTERNAL

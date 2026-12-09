"""What the engine prices: services (nodes), connections (edges) and workload assumptions.

The same shapes serve a hand-written list (``POST /cost/estimates``) and a stored architecture
(mapped from the warehouse graph). Service ``config`` uses Terraform attribute names
(``instance_type``, ``multi_az``, ``memory_size`` ...) so a warehouse component's effective
config can be passed through unchanged.
"""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from app.modules.cost.domain.value_objects import UsageProfileName
from app.shared.vocabulary import Intent, Provider


@dataclass(frozen=True, slots=True)
class ServiceSpec:
    id: str
    type_key: str  # 'aws_lambda_function'
    name: str = ""
    region: str | None = None
    handle: str = ""  # the component handle, when priced from a stored architecture
    parent_id: str | None = None  # containment: vpc > subnet > service
    owner_id: str | None = None  # companion owner (a Lambda owns its log group)
    config: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)  # per-service usage overrides


@dataclass(frozen=True, slots=True)
class ConnectionSpec:
    from_id: str
    to_id: str
    intent: Intent = Intent.ROUTES_TO
    gb_per_month: Decimal | None = None
    id: str | None = None


@dataclass(frozen=True, slots=True)
class CostInput:
    services: tuple[ServiceSpec, ...]
    default_region: str
    connections: tuple[ConnectionSpec, ...] = ()
    provider: Provider = Provider.AWS
    profile: UsageProfileName = UsageProfileName.GROWTH
    usage_overrides: dict[str, Any] = field(default_factory=dict)  # applied to every service


@dataclass(frozen=True, slots=True)
class UsageAssumptions:
    """An architecture's saved workload assumptions (what "Apply" keeps from usage levers).

    The graph holds Terraform config only; requests, storage and the like live here so the live
    estimate and evidence snapshots price the same workload. ``service_usage`` is keyed by the
    public component id (``cmp_…``).
    """

    architecture_id: str
    profile: UsageProfileName = UsageProfileName.GROWTH
    usage_overrides: dict[str, Any] = field(default_factory=dict)
    service_usage: dict[str, dict[str, Any]] = field(default_factory=dict)

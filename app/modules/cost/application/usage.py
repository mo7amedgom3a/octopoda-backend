"""Workload profiles and per-service usage resolution.

Resolution order, later wins: profile preset → estimate-wide ``usageOverrides`` → the service's own
``usage``. Every key is optional; handlers read what they need with a default.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from app.modules.cost.domain.value_objects import UsageProfile, UsageProfileName

PROFILES: dict[UsageProfileName, UsageProfile] = {
    UsageProfileName.SANDBOX: UsageProfile(
        name=UsageProfileName.SANDBOX,
        label="Sandbox / MVP",
        requests_per_month=Decimal(10_000),
        storage_gb=Decimal(5),
        egress_gb=Decimal(10),
        edge_gb=Decimal(1),
    ),
    UsageProfileName.GROWTH: UsageProfile(
        name=UsageProfileName.GROWTH,
        label="Production growth",
        requests_per_month=Decimal(5_000_000),
        storage_gb=Decimal(100),
        egress_gb=Decimal(500),
        edge_gb=Decimal(50),
    ),
    UsageProfileName.SCALE: UsageProfile(
        name=UsageProfileName.SCALE,
        label="High-scale enterprise",
        requests_per_month=Decimal(100_000_000),
        storage_gb=Decimal(2048),
        egress_gb=Decimal(10_240),
        edge_gb=Decimal(1_000),
    ),
}


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


@dataclass(frozen=True, slots=True)
class Usage:
    values: Mapping[str, Any]

    def dec(self, key: str, default: Decimal | int | str = 0) -> Decimal:
        found = _decimal(self.values.get(key))
        return found if found is not None else Decimal(default)

    def has(self, key: str) -> bool:
        return _decimal(self.values.get(key)) is not None

    def flag(self, key: str, default: bool = True) -> bool:
        value = self.values.get(key)
        return value if isinstance(value, bool) else default


def resolve_usage(
    profile: UsageProfile, overrides: Mapping[str, Any], service_usage: Mapping[str, Any]
) -> Usage:
    base: dict[str, Any] = {
        "requests_per_month": profile.requests_per_month,
        "storage_gb": profile.storage_gb,
        "egress_gb": profile.egress_gb,
        "edge_gb": profile.edge_gb,
    }
    return Usage({**base, **dict(overrides), **dict(service_usage)})

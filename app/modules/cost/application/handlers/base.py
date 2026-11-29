"""Handler contract: price one service's *own* (baseline + usage-driven) cost into the scope.

Costs that only exist because of how services are connected (NAT processing, cross-AZ traffic,
egress, ...) are not handlers' business: they belong to ``application/hidden`` rules.
"""

from collections.abc import Callable
from typing import Any

from app.modules.cost.application.scope import PricingScope
from app.modules.cost.domain.inputs import ServiceSpec

Handler = Callable[[ServiceSpec, PricingScope], None]


def config_str(service: ServiceSpec, key: str, default: str) -> str:
    value = service.config.get(key)
    return str(value) if isinstance(value, str) and value else default


def config_bool(service: ServiceSpec, key: str, default: bool = False) -> bool:
    value = service.config.get(key)
    return value if isinstance(value, bool) else default


def config_num(service: ServiceSpec, key: str) -> float | None:
    value: Any = service.config.get(key)
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None

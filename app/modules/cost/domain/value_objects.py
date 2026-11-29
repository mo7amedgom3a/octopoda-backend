"""Cost module value objects: categories, units and the usage-profile vocabulary."""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

HOURS_PER_MONTH = Decimal(730)
MICROS_PER_USD = Decimal(1_000_000)


class CostCategory(StrEnum):
    COMPUTE = "compute"
    STORAGE = "storage"
    REQUESTS = "requests"
    NETWORK = "network"
    OBSERVABILITY = "observability"
    OTHER = "other"


class PurchaseOption(StrEnum):
    ON_DEMAND = "on_demand"
    RESERVED_1YR = "reserved_1yr"
    RESERVED_3YR = "reserved_3yr"
    SPOT = "spot"


class PriceSourceKind(StrEnum):
    RATE_CARD = "rate_card"  # version-controlled YAML in app/modules/cost/rate_cards
    AWS_BULK = "aws_bulk"  # phase 2: AWS Price List bulk JSON


class UsageProfileName(StrEnum):
    SANDBOX = "sandbox"
    GROWTH = "growth"
    SCALE = "scale"


@dataclass(frozen=True, slots=True)
class UsageProfile:
    """Workload assumptions applied when the caller does not know real traffic.

    ``requests_per_month`` flows through every request-driven service; ``storage_gb`` sizes every
    storage service; ``egress_gb`` is the architecture's total internet egress; ``edge_gb`` is the
    data assumed on a connection that carries no ``gbPerMonth`` of its own.
    """

    name: UsageProfileName
    label: str
    requests_per_month: Decimal
    storage_gb: Decimal
    egress_gb: Decimal
    edge_gb: Decimal


def to_micros(usd: Decimal) -> int:
    """USD → integer micro-dollars, rounded half-up at the line level only."""
    return int((usd * MICROS_PER_USD).quantize(Decimal(1), rounding="ROUND_HALF_UP"))

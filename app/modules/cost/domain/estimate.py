"""The engine's output: priced lines, totals, what could not be priced, and the assumptions."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from app.modules.cost.domain.value_objects import CostCategory


@dataclass(frozen=True, slots=True)
class CostLine:
    service_id: str
    label: str  # 'NAT Gateway data processing'
    category: CostCategory
    monthly_micros: int
    quantity: Decimal = Decimal(0)
    unit: str = ""
    unit_price: Decimal = Decimal(0)  # USD per unit
    formula: str = ""  # '730 Hrs x $0.045/Hrs'
    is_hidden: bool = False
    hint: str | None = None
    sku_code: str | None = None
    rule: str | None = None  # hidden-cost rule id that produced the line


@dataclass(frozen=True, slots=True)
class Unpriced:
    service_id: str
    type_key: str
    reason: str


@dataclass(frozen=True, slots=True)
class CostEstimate:
    lines: tuple[CostLine, ...]
    unpriced: tuple[Unpriced, ...]
    assumptions: tuple[str, ...]
    currency: str
    region: str
    profile: str
    price_book_version: str
    price_date: date
    totals_by_category: dict[str, int] = field(default_factory=dict)
    totals_by_service: dict[str, int] = field(default_factory=dict)

    @property
    def total_micros(self) -> int:
        return sum(line.monthly_micros for line in self.lines)

    @property
    def hidden_total_micros(self) -> int:
        return sum(line.monthly_micros for line in self.lines if line.is_hidden)

    @property
    def hints(self) -> tuple[str, ...]:
        seen: dict[str, None] = {}
        for line in self.lines:
            if line.hint:
                seen.setdefault(line.hint, None)
        return tuple(seen)


def build_estimate(
    *,
    lines: list[CostLine],
    unpriced: list[Unpriced],
    assumptions: list[str],
    currency: str,
    region: str,
    profile: str,
    price_book_version: str,
    price_date: date,
) -> CostEstimate:
    by_category: dict[str, int] = defaultdict(int)
    by_service: dict[str, int] = defaultdict(int)
    for line in lines:
        by_category[line.category.value] += line.monthly_micros
        by_service[line.service_id] += line.monthly_micros
    return CostEstimate(
        lines=tuple(lines),
        unpriced=tuple(unpriced),
        assumptions=tuple(dict.fromkeys(assumptions)),
        currency=currency,
        region=region,
        profile=profile,
        price_book_version=price_book_version,
        price_date=price_date,
        totals_by_category=dict(by_category),
        totals_by_service=dict(by_service),
    )

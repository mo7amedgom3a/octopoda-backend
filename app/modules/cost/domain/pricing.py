"""Pure pricing arithmetic over SKU tiers."""

from collections.abc import Sequence
from decimal import Decimal

from app.modules.cost.domain.entities import PriceTier


def tiered_cost(quantity: Decimal, tiers: Sequence[PriceTier]) -> Decimal:
    """Sum ``quantity`` across graduated tiers (each unit is billed at its own tier's rate).

    Quantities below the first tier's ``start`` are free (that is how a free tier is expressed:
    ``[{start: 0, end: 100, rate: 0}, {start: 100, rate: 0.09}]`` or simply ``start: 100``).
    """
    if quantity <= 0:
        return Decimal(0)
    total = Decimal(0)
    for tier in sorted(tiers, key=lambda t: t.start):
        if quantity <= tier.start:
            break
        upper = quantity if tier.end is None else min(quantity, tier.end)
        if upper > tier.start:
            total += (upper - tier.start) * tier.rate
    return total


def first_rate(tiers: Sequence[PriceTier]) -> Decimal:
    """The rate of the lowest tier (for display when a SKU is flat)."""
    return min(tiers, key=lambda t: t.start).rate if tiers else Decimal(0)

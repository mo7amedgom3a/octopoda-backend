"""``PricingReader`` over the cost module's ``PricedRegions``."""

from app.modules.cost.ports.inbound import PricedRegions
from app.shared.vocabulary import Provider


class PricedRegionsAdapter:
    def __init__(self, cost: PricedRegions) -> None:
        self._cost = cost
        self._cache: dict[str, frozenset[str] | None] = {}

    async def priced_regions(self, provider: str) -> frozenset[str] | None:
        if provider not in self._cache:
            try:
                known = Provider(provider)
            except ValueError:
                self._cache[provider] = None
            else:
                self._cache[provider] = await self._cost.priced_regions(known)
        return self._cache[provider]


__all__ = ["PricedRegionsAdapter"]

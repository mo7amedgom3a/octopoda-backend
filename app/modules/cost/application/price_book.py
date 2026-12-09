"""In-memory ``PriceBook``: the slice of SKUs one estimate needs, keyed for O(1) lookup."""

import hashlib
from collections.abc import Iterable
from datetime import date

from app.modules.cost.domain.entities import Sku

GLOBAL_REGION = "global"


class MemoryPriceBook:
    def __init__(self, skus: Iterable[Sku], version: str | None = None) -> None:
        loaded = list(skus)
        self._skus: dict[tuple[str, str, str], Sku] = {
            (s.service_code, s.region, s.sku_code): s for s in loaded
        }
        #: The date the loaded prices were published for. Evidence snapshots freeze it so a
        #: historical estimate can say which price list it used.
        self.price_date = max((s.effective_date for s in loaded), default=date.today())
        self.version = version or self._fingerprint()

    def get(self, service_code: str, region: str, sku_code: str) -> Sku | None:
        return self._skus.get((service_code, region, sku_code)) or self._skus.get(
            (service_code, GLOBAL_REGION, sku_code)
        )

    def codes(self, service_code: str, region: str, prefix: str) -> list[tuple[str, Sku]]:
        found: dict[str, Sku] = {}
        for (code_service, code_region, code), sku in self._skus.items():
            if code_service != service_code or not code.startswith(prefix):
                continue
            if code_region == region or (code_region == GLOBAL_REGION and code not in found):
                found[code] = sku
        return sorted(found.items())

    def regions(self) -> frozenset[str]:
        return frozenset(region for _, region, _ in self._skus if region != GLOBAL_REGION)

    def __len__(self) -> int:
        return len(self._skus)

    def _fingerprint(self) -> str:
        digest = hashlib.sha256()
        for key in sorted(self._skus):
            sku = self._skus[key]
            digest.update(f"{key}|{sku.effective_date}|{[t.model_dump_json() for t in sku.tiers]}".encode())
        return f"pb_{digest.hexdigest()[:12]}"

"""Persistence and lookup contracts the application depends on."""

from collections.abc import Iterable, Sequence
from datetime import date
from typing import Protocol

from app.modules.cost.domain.entities import PriceSource, Sku
from app.modules.cost.domain.inputs import UsageAssumptions
from app.modules.cost.domain.value_objects import PriceSourceKind
from app.shared.vocabulary import Provider


class PriceBook(Protocol):
    """Synchronous, in-memory price lookup used while the engine runs (no I/O mid-estimate)."""

    version: str
    #: Latest effective date among the loaded SKUs; stamped on the estimate for evidence.
    price_date: date

    def get(self, service_code: str, region: str, sku_code: str) -> Sku | None: ...

    def regions(self) -> frozenset[str]: ...

    def codes(self, service_code: str, region: str, prefix: str) -> list[tuple[str, Sku]]:
        """``(sku_code, sku)`` for every code starting with ``prefix`` (cost levers' options)."""
        ...


class UsageAssumptionRepository(Protocol):
    async def get(self, architecture_id: str) -> UsageAssumptions | None: ...

    async def save(self, org_id: str, assumptions: UsageAssumptions) -> None: ...


class SkuRepository(Protocol):
    async def load_book(self, provider: Provider, regions: Iterable[str]) -> PriceBook:
        """Every SKU for ``provider`` in ``regions`` (plus 'global'), loaded once."""

    async def known_regions(self, provider: Provider) -> frozenset[str]: ...

    async def upsert(self, skus: Sequence[Sku]) -> int: ...

    async def record_source(self, source: PriceSource) -> None: ...

    async def prune_offer(
        self, provider: Provider, region: str, offer: str, keep: set[tuple[str, str]]
    ) -> int:
        """Delete ingested SKUs of ``offer`` in ``region`` whose (service_code, sku_code) is not kept."""

    async def source_checksum(self, provider: Provider, kind: PriceSourceKind, name: str) -> str | None:
        """The checksum recorded for a source the last time it was ingested."""

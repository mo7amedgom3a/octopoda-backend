"""Ingest public provider price lists into ``cost.skus`` (phase 2 of the cost engine).

One unit of work is one offer in one region (``AmazonEC2`` / ``eu-west-1``). No database
transaction stays open while a file downloads (EC2 takes minutes): the version check and the
write each use their own short repository scope.

    locate current file → skip if its version was already ingested → stream rows → map → assemble
    tiers → upsert SKUs (source=aws_bulk) → record the source with the file version as checksum

Ingested SKUs replace rate-card SKUs with the same key; rate cards stay as the fallback for codes
the price list does not cover (the upsert never lets a rate card overwrite an ingested row).
"""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import date

from app.modules.cost.application.ingest.assembler import SkuAssembler
from app.modules.cost.application.ingest.aws_mappers import AWS_OFFERS, EXPECTED
from app.modules.cost.domain.entities import PriceSource
from app.modules.cost.domain.repositories import SkuRepository
from app.modules.cost.domain.value_objects import PriceSourceKind
from app.modules.cost.ports.outbound import OfferFile, PriceListSource
from app.shared.clock import utcnow
from app.shared.ids import new_id
from app.shared.vocabulary import Provider

HEARTBEAT_EVERY_ROWS = 20_000

Heartbeat = Callable[[str], None]
#: Opens a repository on a fresh session and commits when the block exits cleanly.
RepositoryScope = Callable[[], AbstractAsyncContextManager[SkuRepository]]


@dataclass(frozen=True, slots=True)
class OfferResult:
    offer: str
    region: str
    status: str  # 'ingested' | 'unchanged' | 'not_offered'
    version: str | None = None
    rows_matched: int = 0
    skus: int = 0
    rejected: tuple[str, ...] = field(default_factory=tuple)
    pruned: int = 0  # ingested SKUs of this offer/region that the new file no longer lists
    missing: tuple[str, ...] = field(default_factory=tuple)  # expected codes the file did not yield

    def as_dict(self) -> dict[str, object]:
        return {
            "offer": self.offer,
            "region": self.region,
            "status": self.status,
            "version": self.version,
            "rowsMatched": self.rows_matched,
            "skus": self.skus,
            "rejected": list(self.rejected),
            "pruned": self.pruned,
            "missing": list(self.missing),
        }


def _effective_date(file: OfferFile) -> date:
    stamp = file.published_at or file.version
    digits = "".join(ch for ch in stamp if ch.isdigit())
    try:
        return date(int(digits[:4]), int(digits[4:6]), int(digits[6:8]))
    except (ValueError, IndexError):
        return utcnow().date()


class PricingIngestService:
    def __init__(self, source: PriceListSource, repositories: RepositoryScope) -> None:
        self._source = source
        self._repositories = repositories

    async def ingest_offer(
        self,
        offer: str,
        region: str,
        *,
        force: bool = False,
        heartbeat: Heartbeat | None = None,
    ) -> OfferResult:
        mapper = AWS_OFFERS.get(offer)
        if mapper is None:
            raise ValueError(f"No mapper for AWS offer '{offer}' (known: {', '.join(AWS_OFFERS)})")
        file = await self._source.locate(offer, region)
        if file is None:
            return OfferResult(offer=offer, region=region, status="not_offered")
        name = f"{offer}/{region}"
        if not force:
            async with self._repositories() as repo:
                previous = await repo.source_checksum(Provider.AWS, PriceSourceKind.AWS_BULK, name)
            if previous == file.version:
                return OfferResult(offer=offer, region=region, status="unchanged", version=file.version)

        assembler = SkuAssembler(Provider.AWS, region, _effective_date(file), offer)
        seen = 0
        async for row in self._source.rows(file):
            seen += 1
            if heartbeat is not None and seen % HEARTBEAT_EVERY_ROWS == 0:
                heartbeat(f"{name}: {seen} rows")
            parsed = mapper(row)
            if parsed is not None:
                assembler.add(parsed)
        skus = assembler.build()
        produced = {(s.service_code, s.sku_code) for s in skus}
        async with self._repositories() as repo:
            await repo.upsert(skus)
            pruned = await repo.prune_offer(Provider.AWS, region, offer, keep=produced)
            await repo.record_source(
                PriceSource(
                    id=new_id(),
                    provider=Provider.AWS,
                    kind=PriceSourceKind.AWS_BULK,
                    name=name,
                    source_url=file.url,
                    effective_date=_effective_date(file),
                    checksum=file.version,
                    sku_count=len(skus),
                    fetched_at=utcnow(),
                )
            )
        report = assembler.report
        return OfferResult(
            offer=offer,
            region=region,
            status="ingested",
            version=file.version,
            rows_matched=report.rows_matched,
            skus=report.skus,
            rejected=tuple(report.rejected),
            pruned=pruned,
            missing=tuple(
                sorted(f"{svc}/{code}" for svc, code in EXPECTED.get(offer, frozenset()) - produced)
            ),
        )

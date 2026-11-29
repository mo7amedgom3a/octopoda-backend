"""Collect parsed rows into SKUs: one SKU per (service_code, sku_code), its rows becoming tiers."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from itertools import pairwise

from app.modules.cost.application.ingest.aws_mappers import ParsedPrice
from app.modules.cost.domain.entities import PriceTier, Sku
from app.modules.cost.domain.value_objects import PriceSourceKind
from app.shared.vocabulary import Provider


@dataclass
class AssemblyReport:
    rows_matched: int = 0
    skus: int = 0
    duplicates: int = 0  # identical rows listed twice (e.g. with and without the USE1- prefix)
    rejected: list[str] = field(default_factory=list)  # sku codes whose tiers did not line up


class SkuAssembler:
    def __init__(self, provider: Provider, region: str, effective_date: date, offer: str) -> None:
        self._offer = offer
        self._provider = provider
        self._region = region
        self._effective = effective_date
        self._rows: dict[tuple[str, str], list[ParsedPrice]] = defaultdict(list)
        self.report = AssemblyReport()

    def add(self, parsed: ParsedPrice) -> None:
        self.report.rows_matched += 1
        bucket = self._rows[(parsed.service_code, parsed.sku_code)]
        if any(p.start == parsed.start and p.end == parsed.end and p.rate == parsed.rate for p in bucket):
            self.report.duplicates += 1
            return
        bucket.append(parsed)

    def build(self) -> list[Sku]:
        skus: list[Sku] = []
        for (service_code, sku_code), rows in sorted(self._rows.items()):
            tiers = _tiers(rows)
            if tiers is None:
                self.report.rejected.append(f"{service_code}/{sku_code}")
                continue
            first = rows[0]
            skus.append(
                Sku(
                    provider=self._provider,
                    service_code=service_code,
                    region=self._region,
                    sku_code=sku_code,
                    billing_unit=first.unit,
                    attributes={**first.attributes, "offer": self._offer},
                    tiers=tiers,
                    source=PriceSourceKind.AWS_BULK,
                    effective_date=self._effective,
                )
            )
        self.report.skus = len(skus)
        return skus


def _tiers(rows: list[ParsedPrice]) -> list[PriceTier] | None:
    """Rows sorted into contiguous ``[start, end)`` tiers, or ``None`` if they overlap or leave gaps."""
    ordered = sorted(rows, key=lambda r: r.start)
    for lower, upper in pairwise(ordered):
        if lower.end is None or lower.end != upper.start:
            return None
    return [PriceTier(start=r.start, end=r.end, rate=r.rate) for r in ordered]

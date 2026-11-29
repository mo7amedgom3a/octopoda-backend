"""Version-controlled rate cards (``app/modules/cost/rate_cards/<provider>/*.yaml``) → SKUs.

A card describes one provider service for a list of regions::

    provider: aws
    serviceCode: AWSLambda
    sourceUrl: https://aws.amazon.com/lambda/pricing/
    effectiveDate: 2025-01-01
    regions: [us-east-1, us-west-2]
    skus:
      - code: requests              # flat rate
        unit: Requests
        rate: 0.0000002
      - code: compute.x86_64        # graduated tiers ([start, end), end omitted = unbounded)
        unit: GB-Second
        tiers: [{end: 6000000000, rate: 0.0000166667}, {start: 6000000000, rate: 0.000015}]
      - prefix: instance.           # a table of codes sharing a unit
        unit: Hrs
        attribute: instanceType
        rates: {t3.micro: 0.0104, t3.small: 0.0208}
    regionOverrides:                # optional: region → code → {rate | tiers}
      eu-west-1: {requests: {rate: 0.00000021}}

Every rate is USD per ``unit``. The same SKUs are written for each listed region, then overrides
replace individual codes.
"""

import hashlib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from pathlib import Path
from typing import Any

import yaml

from app.modules.cost.application.errors import RateCardError
from app.modules.cost.domain.entities import PriceSource, PriceTier, Sku
from app.modules.cost.domain.value_objects import PriceSourceKind
from app.shared.clock import utcnow
from app.shared.ids import new_id
from app.shared.vocabulary import Provider

RATE_CARDS_DIR = Path(__file__).resolve().parents[1] / "rate_cards"


@dataclass(frozen=True, slots=True)
class RateCard:
    source: PriceSource
    skus: tuple[Sku, ...]


def _decimal(value: Any, where: str) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise RateCardError(f"{where}: '{value}' is not a number") from exc


def _tiers(entry: dict[str, Any], where: str) -> list[PriceTier]:
    if "rate" in entry:
        return [PriceTier(rate=_decimal(entry["rate"], where))]
    raw = entry.get("tiers")
    if not isinstance(raw, list) or not raw:
        raise RateCardError(f"{where}: needs 'rate' or a non-empty 'tiers' list")
    tiers = [
        PriceTier(
            start=_decimal(t.get("start", 0), where),
            end=_decimal(t["end"], where) if t.get("end") is not None else None,
            rate=_decimal(t["rate"], where),
        )
        for t in raw
    ]
    ordered = sorted(tiers, key=lambda t: t.start)
    for lower, upper in pairwise(ordered):
        if lower.end is None or lower.end != upper.start:
            raise RateCardError(f"{where}: tiers must be contiguous ([start, end) with no gaps)")
    return ordered


def _expand(entry: dict[str, Any], where: str) -> list[tuple[str, str, dict[str, Any], list[PriceTier]]]:
    unit = entry.get("unit")
    if not unit:
        raise RateCardError(f"{where}: 'unit' is required")
    if "prefix" in entry:
        rates = entry.get("rates")
        if not isinstance(rates, dict) or not rates:
            raise RateCardError(f"{where}: a 'prefix' entry needs a 'rates' table")
        attribute = entry.get("attribute", "name")
        return [
            (
                f"{entry['prefix']}{key}",
                unit,
                {attribute: key},
                [PriceTier(rate=_decimal(rate, f"{where}.{key}"))],
            )
            for key, rate in rates.items()
        ]
    code = entry.get("code")
    if not code:
        raise RateCardError(f"{where}: 'code' or 'prefix' is required")
    return [(code, unit, dict(entry.get("attributes") or {}), _tiers(entry, f"{where}.{code}"))]


def parse_rate_card(raw: bytes, name: str) -> RateCard:
    data = yaml.safe_load(raw)
    if not isinstance(data, dict):
        raise RateCardError(f"{name}: not a mapping")
    try:
        provider = Provider(data["provider"])
        service_code = str(data["serviceCode"])
        regions = [str(r) for r in data["regions"]]
        effective = data["effectiveDate"]
    except (KeyError, ValueError, TypeError) as exc:
        raise RateCardError(f"{name}: provider, serviceCode, regions and effectiveDate are required") from exc
    if not isinstance(effective, date):
        raise RateCardError(f"{name}: effectiveDate must be a YYYY-MM-DD date")

    base: dict[str, tuple[str, dict[str, Any], list[PriceTier]]] = {}
    for index, entry in enumerate(data.get("skus") or []):
        for code, unit, attributes, tiers in _expand(entry, f"{name}.skus[{index}]"):
            if code in base:
                raise RateCardError(f"{name}: duplicate sku code '{code}'")
            base[code] = (unit, attributes, tiers)
    overrides: dict[str, Any] = data.get("regionOverrides") or {}
    stray = set(overrides) - set(regions)
    if stray:
        raise RateCardError(f"{name}: regionOverrides for unlisted regions {sorted(stray)}")

    skus: list[Sku] = []
    for region in regions:
        region_overrides = overrides.get(region) or {}
        unknown = set(region_overrides) - set(base)
        if unknown:
            raise RateCardError(f"{name}: overrides for unknown codes {sorted(unknown)} in {region}")
        for code, (unit, attributes, base_tiers) in base.items():
            tiers = (
                _tiers(region_overrides[code], f"{name}.{region}.{code}")
                if code in region_overrides
                else base_tiers
            )
            skus.append(
                Sku(
                    provider=provider,
                    service_code=service_code,
                    region=region,
                    sku_code=code,
                    billing_unit=unit,
                    attributes=attributes,
                    tiers=tiers,
                    source=PriceSourceKind.RATE_CARD,
                    effective_date=effective,
                )
            )
    source = PriceSource(
        id=new_id(),
        provider=provider,
        kind=PriceSourceKind.RATE_CARD,
        name=name,
        source_url=data.get("sourceUrl"),
        effective_date=effective,
        checksum=hashlib.sha256(raw).hexdigest(),
        sku_count=len(skus),
        fetched_at=utcnow(),
    )
    return RateCard(source=source, skus=tuple(skus))


def load_rate_cards(root: Path = RATE_CARDS_DIR) -> list[RateCard]:
    cards = []
    for path in sorted(root.glob("*/*.yaml")):
        cards.append(parse_rate_card(path.read_bytes(), f"{path.parent.name}/{path.name}"))
    if not cards:
        raise RateCardError(f"No rate cards found under {root}")
    return cards

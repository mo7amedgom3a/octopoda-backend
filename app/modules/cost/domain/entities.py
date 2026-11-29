"""Persisted pricing records: the normalized SKU catalog and where each batch came from.

Unit rates are exact ``Decimal`` USD amounts, not micros: several public rates are below one
micro-dollar per unit (Lambda requests are $0.0000002 each). Money leaves the engine as integer
micros per line (see ``domain/estimate.py``).
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import Field

from app.modules.cost.domain.value_objects import PriceSourceKind, PurchaseOption
from app.shared.entity import Document, Entity
from app.shared.vocabulary import Provider


class PriceTier(Document):
    """``rate`` USD per unit for quantities in ``[start, end)``; ``end=None`` is unbounded."""

    start: Decimal = Decimal(0)
    end: Decimal | None = None
    rate: Decimal


class Sku(Entity):
    provider: Provider
    service_code: str  # 'AWSLambda', 'AmazonEC2'
    region: str  # 'us-east-1' (or 'global')
    sku_code: str  # engine lookup key, e.g. 'instance.t3.micro'
    purchase_option: PurchaseOption = PurchaseOption.ON_DEMAND
    billing_unit: str  # 'Hrs', 'GB-Mo', 'Requests', 'GB'
    attributes: dict[str, Any] = Field(default_factory=dict)
    tiers: list[PriceTier]
    currency: str = "USD"
    source: PriceSourceKind = PriceSourceKind.RATE_CARD
    effective_date: date


class PriceSource(Entity):
    """One ingested batch (a rate-card file or a bulk offer file) and its checksum."""

    provider: Provider
    kind: PriceSourceKind
    name: str  # 'aws/lambda.yaml', 'AmazonEC2/us-east-1'
    source_url: str | None = None
    effective_date: date
    checksum: str
    sku_count: int
    fetched_at: datetime


__all__ = ["PriceSource", "PriceTier", "Sku"]

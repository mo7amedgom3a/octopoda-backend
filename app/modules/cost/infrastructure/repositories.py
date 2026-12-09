"""SQL implementations of ``SkuRepository`` and ``UsageAssumptionRepository``."""

from collections.abc import Iterable, Sequence
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.cost.application.price_book import GLOBAL_REGION, MemoryPriceBook
from app.modules.cost.domain.entities import PriceSource, Sku, UsageAssumptionRecord
from app.modules.cost.domain.inputs import UsageAssumptions
from app.modules.cost.domain.value_objects import PriceSourceKind, UsageProfileName
from app.modules.cost.infrastructure.mappers import to_entity, to_values
from app.modules.cost.infrastructure.models import PriceSourceRow, SkuRow, UsageAssumptionRow
from app.shared.clock import utcnow
from app.shared.vocabulary import Provider

_SKU_KEY = ("provider", "service_code", "region", "sku_code", "purchase_option")
_SOURCE_KEY = ("provider", "kind", "name")
_UPSERT_BATCH = 500


class SqlSkuRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def load_book(self, provider: Provider, regions: Iterable[str]) -> MemoryPriceBook:
        wanted = {*regions, GLOBAL_REGION}
        rows = await self._session.scalars(
            sa.select(SkuRow).where(SkuRow.provider == provider, SkuRow.region.in_(wanted))
        )
        return MemoryPriceBook(to_entity(Sku, row) for row in rows)

    async def known_regions(self, provider: Provider) -> frozenset[str]:
        rows = await self._session.scalars(
            sa.select(SkuRow.region).where(SkuRow.provider == provider).distinct()
        )
        return frozenset(r for r in rows if r != GLOBAL_REGION)

    async def upsert(self, skus: Sequence[Sku]) -> int:
        now = utcnow()
        for start in range(0, len(skus), _UPSERT_BATCH):
            batch = [
                {**to_values(sku, SkuRow), "created_at": now, "updated_at": now}
                for sku in skus[start : start + _UPSERT_BATCH]
            ]
            stmt = insert(SkuRow).values(batch)
            updatable = {c: stmt.excluded[c] for c in batch[0] if c not in {"id", "created_at", *_SKU_KEY}}
            # Ingested prices always win; a rate card only updates rows that came from a rate card.
            precedence = sa.or_(
                stmt.excluded.source == PriceSourceKind.AWS_BULK.value,
                SkuRow.source == PriceSourceKind.RATE_CARD,
            )
            await self._session.execute(
                stmt.on_conflict_do_update(index_elements=list(_SKU_KEY), set_=updatable, where=precedence)
            )
        return len(skus)

    async def prune_offer(
        self, provider: Provider, region: str, offer: str, keep: set[tuple[str, str]]
    ) -> int:
        rows = await self._session.execute(
            sa.select(SkuRow.id, SkuRow.service_code, SkuRow.sku_code).where(
                SkuRow.provider == provider,
                SkuRow.region == region,
                SkuRow.source == PriceSourceKind.AWS_BULK,
                SkuRow.attributes["offer"].astext == offer,
            )
        )
        stale = [row.id for row in rows if (row.service_code, row.sku_code) not in keep]
        if stale:
            await self._session.execute(sa.delete(SkuRow).where(SkuRow.id.in_(stale)))
        return len(stale)

    async def source_checksum(self, provider: Provider, kind: PriceSourceKind, name: str) -> str | None:
        found: str | None = await self._session.scalar(
            sa.select(PriceSourceRow.checksum).where(
                PriceSourceRow.provider == provider,
                PriceSourceRow.kind == kind,
                PriceSourceRow.name == name,
            )
        )
        return found

    async def record_source(self, source: PriceSource) -> None:
        now = utcnow()
        values = {**to_values(source, PriceSourceRow), "created_at": now, "updated_at": now}
        stmt = insert(PriceSourceRow).values(values)
        updatable = {c: stmt.excluded[c] for c in values if c not in {"id", "created_at", *_SOURCE_KEY}}
        await self._session.execute(
            stmt.on_conflict_do_update(index_elements=list(_SOURCE_KEY), set_=updatable)
        )


class SqlUsageAssumptionRepository:
    """``UsageAssumptionRepository``: one row per architecture, replaced on save."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, architecture_id: str) -> UsageAssumptions | None:
        row = await self._session.get(UsageAssumptionRow, _uuid(architecture_id))
        if row is None:
            return None
        record = to_entity(UsageAssumptionRecord, row)
        try:
            profile = UsageProfileName(record.profile)
        except ValueError:
            profile = UsageProfileName.GROWTH
        return UsageAssumptions(
            architecture_id=architecture_id,
            profile=profile,
            usage_overrides=dict(record.usage_overrides),
            service_usage={k: dict(v) for k, v in record.service_usage.items() if isinstance(v, dict)},
        )

    async def save(self, org_id: str, assumptions: UsageAssumptions) -> None:
        values = {
            "architecture_id": _uuid(assumptions.architecture_id),
            "org_id": _uuid(org_id),
            "profile": assumptions.profile.value,
            "usage_overrides": _json(assumptions.usage_overrides),
            "service_usage": _json(assumptions.service_usage),
            "created_at": utcnow(),
            "updated_at": utcnow(),
        }
        statement = insert(UsageAssumptionRow).values(**values)
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=[UsageAssumptionRow.architecture_id],
                set_={
                    "profile": statement.excluded.profile,
                    "usage_overrides": statement.excluded.usage_overrides,
                    "service_usage": statement.excluded.service_usage,
                    "updated_at": statement.excluded.updated_at,
                },
            )
        )


def _uuid(value: str) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


def _json(value: Any) -> Any:
    """JSONB-safe copy: ``Decimal`` → ``float`` (usage values are plain numbers)."""
    if isinstance(value, dict):
        return {str(k): _json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json(v) for v in value]
    if isinstance(value, Decimal):
        return float(value)
    return value

"""SqlSkuRepository rules for ingestion against a real Postgres (throwaway region ``zz-test-1``):
ingested prices beat rate cards, a rate card never overwrites an ingested row, and pruning removes
only stale SKUs of the same offer."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from datetime import date
from decimal import Decimal

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.modules.cost.domain.entities import PriceTier, Sku
from app.modules.cost.domain.value_objects import PriceSourceKind
from app.modules.cost.infrastructure.repositories import SqlSkuRepository
from app.shared.vocabulary import Provider

REGION = "zz-test-1"


def _database_ready() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(sa.text("SELECT 1 FROM cost.skus LIMIT 0"))
            return True
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _database_ready(), reason="cost schema not available")


async def _purge() -> None:
    engine = create_async_engine(get_settings().database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.text("DELETE FROM cost.skus WHERE region = :r"), {"r": REGION})
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    asyncio.run(_purge())
    yield
    asyncio.run(_purge())


async def _session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(get_settings().database_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            yield session
    finally:
        await engine.dispose()


def _sku(code: str, rate: str, source: PriceSourceKind, offer: str | None = None) -> Sku:
    return Sku(
        provider=Provider.AWS,
        service_code="AWSLambda",
        region=REGION,
        sku_code=code,
        billing_unit="Requests",
        attributes={"offer": offer} if offer else {},
        tiers=[PriceTier(rate=Decimal(rate))],
        source=source,
        effective_date=date(2026, 11, 25),
    )


async def _rates() -> dict[str, tuple[str, Decimal]]:
    async for session in _session():
        book = await SqlSkuRepository(session).load_book(Provider.AWS, [REGION])
        result = {}
        for code in ("requests", "compute.x86_64", "compute.arm64"):
            sku = book.get("AWSLambda", REGION, code)
            if sku is not None:
                result[code] = (sku.source.value, sku.tiers[0].rate)
        return result
    return {}


async def _write(*skus: Sku) -> None:
    async for session in _session():
        await SqlSkuRepository(session).upsert(list(skus))
        await session.commit()


async def test_ingested_prices_win_over_rate_cards_both_ways() -> None:
    await _write(_sku("requests", "0.0000002", PriceSourceKind.RATE_CARD))
    await _write(_sku("requests", "0.0000003", PriceSourceKind.AWS_BULK, "AWSLambda"))
    assert (await _rates())["requests"] == ("aws_bulk", Decimal("0.0000003"))
    await _write(_sku("requests", "0.0000009", PriceSourceKind.RATE_CARD))  # reseeding a card
    assert (await _rates())["requests"] == ("aws_bulk", Decimal("0.0000003"))


async def test_prune_removes_only_stale_skus_of_the_same_offer() -> None:
    await _write(
        _sku("requests", "1", PriceSourceKind.AWS_BULK, "AWSLambda"),
        _sku("compute.x86_64", "1", PriceSourceKind.AWS_BULK, "AWSLambda"),
        _sku("compute.arm64", "1", PriceSourceKind.RATE_CARD),
    )
    async for session in _session():
        pruned = await SqlSkuRepository(session).prune_offer(
            Provider.AWS, REGION, "AWSLambda", keep={("AWSLambda", "requests")}
        )
        await session.commit()
    assert pruned == 1
    assert set(await _rates()) == {"requests", "compute.arm64"}

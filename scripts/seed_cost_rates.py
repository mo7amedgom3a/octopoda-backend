"""Seed ``cost.skus`` from the version-controlled rate cards (idempotent).

    uv run python -m scripts.seed_cost_rates --check   # validate the cards, no database
    uv run python -m scripts.seed_cost_rates           # upsert every SKU + record its source

Upserts on (provider, service_code, region, sku_code, purchase_option), so running twice changes
nothing and editing a rate in a card updates it in place. All writes are one transaction.
"""

import argparse
import asyncio
from pathlib import Path

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.modules.cost.application.errors import RateCardError
from app.modules.cost.application.rate_cards import RATE_CARDS_DIR, RateCard, load_rate_cards
from app.modules.cost.application.services import CostService, SyncReport
from app.modules.cost.infrastructure.repositories import SqlSkuRepository


def _summary(cards: list[RateCard]) -> None:
    for card in cards:
        regions = sorted({sku.region for sku in card.skus})
        print(f"  {card.source.name:26s} skus={card.source.sku_count:4d} regions={','.join(regions)}")


async def _seed(cards: list[RateCard]) -> SyncReport:
    engine = create_async_engine(get_settings().database_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session, session.begin():
            return await CostService(SqlSkuRepository(session)).sync_rate_cards(cards)
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--cards", type=Path, default=RATE_CARDS_DIR)
    parser.add_argument("--check", action="store_true", help="validate only; no database")
    args = parser.parse_args()

    try:
        cards = load_rate_cards(args.cards.resolve())
    except RateCardError as exc:
        print(f"invalid rate cards: {exc.message}")
        return 1
    _summary(cards)
    if args.check:
        print(f"rate cards are valid ({len(cards)} cards)")
        return 0
    report = asyncio.run(_seed(cards))
    print(f"cost rates seeded: {report.cards} cards, {report.skus} skus")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

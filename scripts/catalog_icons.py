"""Suggest ``catalog.icons`` keys for a kind (curation helper; reads the database only).

    uv run python -m scripts.catalog_icons --query lambda
    uv run python -m scripts.catalog_icons --query "simple storage" --set resource

Icon keys go into a definition's ``metadata.icon``; the API turns them into
``<ASSETS_CDN_BASE_URL>/<object key>``, so a definition never stores a URL.
"""

import argparse
import asyncio

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.modules.catalog.infrastructure.models import IconRow


async def _search(query: str, icon_set: str | None, limit: int) -> list[tuple[str, str]]:
    engine = create_async_engine(get_settings().database_url)
    try:
        pattern = f"%{query.strip()}%"
        stmt = (
            sa.select(IconRow.key, IconRow.name)
            .where(sa.or_(IconRow.key.ilike(pattern), IconRow.name.ilike(pattern)))
            .order_by(IconRow.key)
            .limit(limit)
        )
        if icon_set:
            stmt = stmt.where(IconRow.icon_set == icon_set)
        async with engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [(str(row.key), str(row.name)) for row in rows]
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--query", required=True, help="match against icon key or name")
    parser.add_argument("--set", dest="icon_set", choices=["resource", "service", "category", "group"])
    parser.add_argument("--limit", type=int, default=25)
    args = parser.parse_args()

    matches = asyncio.run(_search(args.query, args.icon_set, args.limit))
    if not matches:
        print("no icons matched")
        return 1
    for key, name in matches:
        print(f"{key:70s} {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

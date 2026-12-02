"""Ingest the agents' RAG corpus into ``agents.knowledge_chunks`` (idempotent).

    uv run python -m scripts.agents_ingest              # built-in corpus + catalog kinds
    uv run python -m scripts.agents_ingest --no-catalog # built-in corpus only

Embeds new chunks when ``AGENTS_EMBEDDING_MODEL`` is set (through the AI gateway); without it the
chunks are searchable by keyword only. The worker runs the same job weekly when
``AGENTS_KNOWLEDGE_INGEST_ENABLED=true``.
"""

import argparse
import asyncio
import json

from app.api.deps import run_knowledge_ingest
from app.core.config import get_settings
from app.core.db.session import dispose_engine, init_engine


async def _main(include_catalog: bool) -> None:
    init_engine(get_settings())
    try:
        stats = await run_knowledge_ingest(include_catalog=include_catalog)
    finally:
        await dispose_engine()
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-catalog", action="store_true", help="skip the catalog kind documents")
    asyncio.run(_main(include_catalog=not parser.parse_args().no_catalog))

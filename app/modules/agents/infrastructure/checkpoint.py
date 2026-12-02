"""The LangGraph checkpointer of durable runs: Postgres tables in the ``agents`` schema.

One ``AsyncPostgresSaver`` per worker process over a psycopg pool (the library creates and
migrates its own tables with ``setup()``, idempotently, at worker start). The DSN is
``AGENTS_CHECKPOINT_DSN`` or ``DATABASE_URL`` in plain ``postgresql://`` form.
"""

from __future__ import annotations

import asyncio

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.core.config import Settings

SCHEMA = "agents"
_SAVER: AsyncPostgresSaver | None = None
_LOCK = asyncio.Lock()


def checkpoint_dsn(settings: Settings) -> str:
    dsn = settings.agents_checkpoint_dsn or settings.database_url
    for prefix in ("postgresql+asyncpg://", "postgresql+psycopg://", "postgres://"):
        if dsn.startswith(prefix):
            return "postgresql://" + dsn[len(prefix) :]
    return dsn


async def get_checkpointer(settings: Settings) -> AsyncPostgresSaver:
    global _SAVER
    async with _LOCK:
        if _SAVER is None:
            pool = AsyncConnectionPool(
                conninfo=checkpoint_dsn(settings),
                min_size=1,
                max_size=8,
                open=False,
                kwargs={
                    "autocommit": True,
                    "prepare_threshold": 0,
                    "row_factory": dict_row,
                    "options": f"-c search_path={SCHEMA}",
                },
            )
            await pool.open()
            saver = AsyncPostgresSaver(pool)  # type: ignore[arg-type]
            await saver.setup()
            _SAVER = saver
        return _SAVER


__all__ = ["checkpoint_dsn", "get_checkpointer"]

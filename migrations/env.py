"""Alembic environment (async) wired to the app settings and shared metadata.

Every bounded context owns one Postgres schema (see docs/data-model.md). Autogenerate compares
only those schemas and ignores tables the app does not own (e.g. LangGraph checkpoint tables in
``agents``), so they are never proposed for removal.
"""

import asyncio
from importlib import import_module
from logging.config import fileConfig
from typing import Any

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.core.db.base import Base
from app.core.module_registry import MODULE_NAMES

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Shared-kernel tables (schema ``core``).
import_module("app.core.events.models")
import_module("app.core.db.idempotency")
# Every module's ORM models register on Base.metadata.
for name in MODULE_NAMES:
    import_module(f"app.modules.{name}.infrastructure.models")

target_metadata = Base.metadata
DATABASE_URL = get_settings().database_url
OWNED_SCHEMAS = sorted({t.schema for t in target_metadata.tables.values() if t.schema})


def include_name(name: str | None, type_: str, parent_names: Any) -> bool:
    if type_ == "schema":
        return name in OWNED_SCHEMAS
    return True


def include_object(obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any) -> bool:
    # A table that exists in the DB but not in our metadata belongs to someone else.
    return not (type_ == "table" and reflected and compare_to is None)


COMMON: dict[str, Any] = {
    "target_metadata": target_metadata,
    "compare_type": True,
    "include_schemas": True,
    "include_name": include_name,
    "include_object": include_object,
    "version_table_schema": "public",
}


def run_migrations_offline() -> None:
    context.configure(url=DATABASE_URL, literal_binds=True, dialect_opts={"paramstyle": "named"}, **COMMON)
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, **COMMON)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(DATABASE_URL)
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())

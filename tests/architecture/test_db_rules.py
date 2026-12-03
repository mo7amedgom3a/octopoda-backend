"""Database rules (docs/data-model.md): the database stores data only.

- no foreign keys, CHECK constraints or server defaults (business rules live in the backend)
- every table lives in its owning module's Postgres schema
- every tenant table carries ``org_id`` and an index (or PK) that leads with it
- every ORM row class has a Pydantic entity mapped in its module's ``mappers.ROW_FOR``
"""

from importlib import import_module

import pytest
import sqlalchemy as sa

from app.core.db.base import Base
from app.core.module_registry import MODULE_NAMES

SCHEMA_FOR_MODULE = {name: name for name in MODULE_NAMES} | {"git_integration": "git"}
MODULES_WITHOUT_TABLES = {"dsl", "mcp", "ui_schema", "insights"}
CORE_MODEL_MODULES = ("app.core.events.models", "app.core.db.idempotency")
GLOBAL_TABLES = {
    "cost.skus",
    "cost.price_sources",
    "identity.organizations",
    "identity.users",
    "sync.adapter_manifests",
}  # + every catalog.* table


def _load_all() -> None:
    for name in CORE_MODEL_MODULES:
        import_module(name)
    for name in MODULE_NAMES:
        import_module(f"app.modules.{name}.infrastructure.models")


_load_all()
TABLES = list(Base.metadata.tables.values())


def _ids(tables: list[sa.Table]) -> list[str]:
    return [t.fullname for t in tables]


@pytest.mark.parametrize("table", TABLES, ids=_ids(TABLES))
def test_no_foreign_keys_checks_or_server_defaults(table: sa.Table) -> None:
    assert not table.foreign_keys, f"{table.fullname} declares a foreign key"
    checks = [c for c in table.constraints if isinstance(c, sa.CheckConstraint)]
    assert not checks, f"{table.fullname} declares CHECK constraints"
    defaults = [c.name for c in table.columns if c.server_default is not None or c.server_onupdate]
    assert not defaults, f"{table.fullname} has server defaults on {defaults}"
    enum_checks = [c.name for c in table.columns if isinstance(c.type, sa.Enum) and c.type.create_constraint]
    assert not enum_checks, f"{table.fullname} enum columns would create CHECKs: {enum_checks}"


@pytest.mark.parametrize("table", TABLES, ids=_ids(TABLES))
def test_tenant_tables_are_scoped_and_indexed_by_org(table: sa.Table) -> None:
    if table.schema == "catalog" or table.fullname in GLOBAL_TABLES:
        assert "org_id" not in table.columns, f"global table {table.fullname} must not carry org_id"
        return
    assert "org_id" in table.columns, f"{table.fullname} is a tenant table without org_id"
    leading = [idx.columns.values()[0].name for idx in table.indexes if len(idx.columns)]
    pk_cols = [c.name for c in table.primary_key.columns]
    assert "org_id" in leading or pk_cols[:1] == ["org_id"], (
        f"{table.fullname} has no index leading with org_id"
    )


@pytest.mark.parametrize("module", sorted(set(MODULE_NAMES) - MODULES_WITHOUT_TABLES))
def test_module_tables_live_in_module_schema_and_are_mapped(module: str) -> None:
    models = import_module(f"app.modules.{module}.infrastructure.models")
    mappers = import_module(f"app.modules.{module}.infrastructure.mappers")

    rows = {
        obj
        for obj in vars(models).values()
        if isinstance(obj, type)
        and issubclass(obj, Base)
        and obj is not Base
        and obj.__module__ == models.__name__
    }
    assert rows, f"{module} declares no tables"
    for row in rows:
        assert row.__table__.schema == SCHEMA_FOR_MODULE[module], f"{row.__name__} is outside schema"
    assert set(mappers.ROW_FOR.values()) == rows, f"{module}: ROW_FOR does not cover every row class"


@pytest.mark.parametrize("module", sorted(MODULES_WITHOUT_TABLES))
def test_stateless_modules_have_no_tables(module: str) -> None:
    models = import_module(f"app.modules.{module}.infrastructure.models")
    assert not [
        o for o in vars(models).values() if isinstance(o, type) and issubclass(o, Base) and o is not Base
    ]

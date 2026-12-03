"""Catalog seeding against a real Postgres (skipped when the migrated DB is unavailable).

Seeding is idempotent by construction (deterministic ids), so running it here against the dev
database is safe and is the strongest check we have that the pipeline works end to end.
"""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import get_settings
from app.modules.catalog.application.catalog_set import (
    CatalogSet,
    assemble_all,
    load_catalog_set,
)
from app.modules.catalog.infrastructure.seed import seed_catalog
from scripts.catalog_schema import load_kinds_file

BACKEND = Path(__file__).resolve().parents[2]
KINDS_FILE = BACKEND / "catalog" / "aws" / "kinds.yaml"
DEFINITIONS_DIR = BACKEND / "app" / "modules" / "catalog" / "definitions"

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.fixture(scope="module")
def catalog() -> CatalogSet:
    kinds = load_kinds_file(KINDS_FILE)
    return load_catalog_set(
        definitions_dir=DEFINITIONS_DIR,
        provider=kinds.provider,
        generated_dir=BACKEND / "catalog" / kinds.provider / kinds.version,
        roles={spec.type_key: spec.role for spec in kinds.kinds},
        source_version=kinds.version,
    )


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(get_settings().database_url)
    try:
        async with engine.connect() as conn:
            await conn.execute(sa.text("SELECT 1 FROM catalog.resource_types LIMIT 0"))
    except Exception as exc:  # noqa: BLE001 - any failure means "not available"
        await engine.dispose()
        pytest.skip(f"database with the catalog schema is not available: {exc.__class__.__name__}")
    try:
        yield engine
    finally:
        await engine.dispose()


async def test_seed_is_idempotent(engine: AsyncEngine, catalog: CatalogSet) -> None:
    first = await seed_catalog(engine, catalog)
    second = await seed_catalog(engine, catalog)
    assert first.counts == second.counts
    assert first.counts["resource_types"] == 30
    assert first.counts["resource_schema_versions"] == 30
    assert first.counts["resource_attributes"] > 500
    assert first.counts["connection_rules"] >= 8
    assert first.counts["containment_rules"] >= 8


async def test_every_kind_has_a_resolvable_schema(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                sa.text(
                    "SELECT rt.type_key, sv.required_attrs, sv.json_schema, sv.ui_hints "
                    "FROM catalog.resource_types rt "
                    "JOIN catalog.resource_schema_versions sv ON sv.id = rt.latest_schema_version_id"
                )
            )
        ).all()
    assert len(rows) >= 19
    for type_key, required_attrs, schema, hints in rows:
        properties = set((schema or {}).get("properties") or {})
        # `generic` is the synthetic escape hatch: a free-form schema with no provider attributes.
        free_form = (schema or {}).get("additionalProperties") is True
        assert properties or free_form, f"{type_key}: empty schema"
        assert set(required_attrs or []) <= set((schema or {}).get("required") or []), type_key
        assert (hints or {}).get("icon", "").startswith("aws/"), type_key


async def test_icon_keys_exist_in_the_catalog(engine: AsyncEngine, catalog: CatalogSet) -> None:
    assembled = assemble_all(catalog)
    keys = {kind.ui_hints["icon"] for kind in assembled.values()}
    async with engine.connect() as conn:
        present = set(
            (
                await conn.execute(
                    sa.text("SELECT key FROM catalog.icons WHERE key = ANY(:keys)"),
                    {"keys": sorted(keys)},
                )
            ).scalars()
        )
    assert keys <= present, sorted(keys - present)

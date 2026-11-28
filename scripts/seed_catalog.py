"""Seed ``catalog.*`` from the curated definitions + the generated Terraform surface (idempotent).

    uv run python -m scripts.seed_catalog --check      # validate the definitions, no database
    uv run python -m scripts.seed_catalog --dry-run    # validate + assemble, no writes
    uv run python -m scripts.seed_catalog              # upsert the catalog
    uv run python -m scripts.seed_catalog --prune      # also delete rule rows the seed dropped

Every row gets a deterministic id, so running twice changes nothing. All writes are one
transaction; an invalid definition aborts before anything is written. Icons are keys from
``catalog.icons`` (populate them with ``make sync-icons``); the API turns them into CDN URLs.
"""

import argparse
import asyncio
import json
from pathlib import Path

from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.modules.catalog.application.catalog_set import (
    assemble_all,
    load_catalog_set,
    validate_catalogset,
)
from app.modules.catalog.infrastructure.seed import CatalogSeedError, seed_catalog
from scripts.catalog_schema import load_kinds_file

BACKEND = Path(__file__).resolve().parents[1]
DEFAULT_DEFINITIONS = BACKEND / "app" / "modules" / "catalog" / "definitions"
DEFAULT_CATALOG = BACKEND / "catalog" / "aws"
DEFAULT_KINDS = DEFAULT_CATALOG / "kinds.yaml"


def _summary(assembled) -> None:
    print(f"{len(assembled)} kinds")
    for type_key, kind in sorted(assembled.items()):
        definition = kind.definition
        print(
            f"  {type_key:26s} {kind.role:10s} attrs={len(kind.attributes):3d} "
            f"required={len(kind.required_attrs):2d} companions={len(definition.companions):2d} "
            f"schema={kind.schema_hash[:12]}"
        )
        print(f"    icon {definition.metadata.icon}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--definitions", type=Path, default=DEFAULT_DEFINITIONS)
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--kinds", type=Path, default=DEFAULT_KINDS)
    parser.add_argument("--check", action="store_true", help="validate only; no database")
    parser.add_argument("--dry-run", action="store_true", help="assemble and report; no writes")
    parser.add_argument("--prune", action="store_true", help="delete rule rows absent from the seed")
    parser.add_argument("--skip-icon-check", action="store_true", help="do not verify icon keys")
    args = parser.parse_args()

    kinds = load_kinds_file(args.kinds.resolve())
    roles = {spec.type_key: spec.role for spec in kinds.kinds}
    catalog = load_catalog_set(
        definitions_dir=args.definitions.resolve(),
        provider=kinds.provider,
        generated_dir=args.catalog.resolve() / kinds.version,
        roles=roles,
        source_version=kinds.version,
    )

    errors = validate_catalogset(catalog)
    if errors:
        print(f"invalid catalog definitions ({len(errors)}):")
        for error in errors:
            print(f"  - {error}")
        return 1

    assembled = assemble_all(catalog)
    if args.check:
        print(f"catalog definitions are valid ({len(assembled)} kinds)")
        return 0
    if args.dry_run:
        _summary(assembled)
        print(json.dumps({k: v.schema_hash for k, v in assembled.items()}, indent=2)[:400])
        return 0

    settings = get_settings()

    async def run():
        engine = create_async_engine(settings.database_url)
        try:
            return await seed_catalog(engine, catalog, prune=args.prune, check_icons=not args.skip_icon_check)
        finally:
            await engine.dispose()

    try:
        report = asyncio.run(run())
    except CatalogSeedError as exc:
        print(f"seed aborted ({len(exc.errors)} errors):")
        for error in exc.errors:
            print(f"  - {error}")
        return 1

    for table, count in report.counts.items():
        print(f"  {table:28s} {count}")
    if report.pruned:
        print("pruned:")
        for table, count in report.pruned.items():
            print(f"  {table:28s} {count}")
    print(f"catalog seeded: {len(assembled)} kinds")
    sample = assembled[sorted(assembled)[0]]
    base = (settings.assets_cdn_base_url or "").rstrip("/")
    icon = sample.ui_hints.get("icon")
    if base and icon:
        print(f"example icon: {base}/{icon}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

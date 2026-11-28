"""Idempotent catalog seeding: curated definitions + generated Terraform surface → catalog tables.

Every row gets a deterministic id (uuid5 of its natural key), so seeding twice changes nothing and
references stay stable across machines and environments. All writes happen in one transaction: a
broken definition (dangling parent, unknown icon, invalid default) aborts before a single row is
written.
"""

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, cast
from uuid import NAMESPACE_URL, UUID, uuid5

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.core.db.mixins import utcnow
from app.modules.catalog.application.catalog_set import (
    AssembledKind,
    CatalogSet,
    assemble_all,
    validate_catalogset,
)
from app.modules.catalog.domain.value_objects import (
    MappingFidelity,
    ProviderStatus,
    ResourceRole,
    ServiceLifecycle,
)
from app.modules.catalog.infrastructure import models as m

_SCHEMA_SOURCE = "terraform"


def _table(model: Any) -> sa.Table:
    """Declarative ``__table__`` is typed as a generic FromClause; we only use Table features."""
    return cast(sa.Table, model.__table__)


class CatalogSeedError(RuntimeError):
    """The definition set is invalid; nothing was written."""

    def __init__(self, errors: Sequence[str]) -> None:
        super().__init__(f"catalog definitions are invalid ({len(errors)} errors)")
        self.errors = list(errors)


def catalog_id(table: str, key: str) -> UUID:
    """Deterministic id for a seeded row (uuid5 of the natural key)."""
    return uuid5(NAMESPACE_URL, f"octopoda/catalog/{table}/{key}")


@dataclass
class SeedReport:
    counts: dict[str, int] = field(default_factory=dict)
    orphans: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    pruned: dict[str, int] = field(default_factory=dict)


# --- row builders (pure) ---------------------------------------------------------------------


def _rows_provider(catalog: CatalogSet) -> list[dict[str, Any]]:
    provider = catalog.taxonomy.provider
    return [
        {
            "id": provider.id,
            "name": provider.name,
            "iac_namespaces": list(provider.iac_namespaces),
            "status": ProviderStatus(provider.status),
        }
    ]


def _rows_scope_levels(catalog: CatalogSet) -> list[dict[str, Any]]:
    provider_id = catalog.taxonomy.provider.id
    return [
        {
            "provider_id": provider_id,
            "id": level.id,
            "name": level.name,
            "depth": level.depth,
            "parent_id": level.parent,
            "is_billing_boundary": level.is_billing_boundary,
            "is_location": level.is_location,
        }
        for level in catalog.taxonomy.scope_levels
    ]


def _rows_regions(catalog: CatalogSet) -> list[dict[str, Any]]:
    provider_id = catalog.taxonomy.provider.id
    return [
        {
            "provider_id": provider_id,
            "code": region.code,
            "name": region.name,
            "geography": region.geography,
            "country_code": region.country_code,
            "zones": list(region.zones),
            "sovereign": region.sovereign,
        }
        for region in catalog.taxonomy.regions
    ]


def _provider_category_ids(catalog: CatalogSet) -> dict[str, UUID]:
    provider_id = catalog.taxonomy.provider.id
    return {
        category.slug: catalog_id("provider_categories", f"{provider_id}/{category.slug}")
        for category in catalog.taxonomy.provider_categories
    }


def _rows_provider_categories(catalog: CatalogSet) -> list[dict[str, Any]]:
    provider_id = catalog.taxonomy.provider.id
    ids = _provider_category_ids(catalog)
    return [
        {
            "id": ids[category.slug],
            "provider_id": provider_id,
            "slug": category.slug,
            "name": category.name,
            "parent_id": None,
        }
        for category in catalog.taxonomy.provider_categories
    ]


def _service_ids(catalog: CatalogSet) -> dict[str, UUID]:
    provider_id = catalog.taxonomy.provider.id
    return {
        service.slug: catalog_id("services", f"{provider_id}/{service.slug}")
        for service in catalog.taxonomy.services
    }


def _rows_services(catalog: CatalogSet) -> list[dict[str, Any]]:
    provider_id = catalog.taxonomy.provider.id
    ids = _service_ids(catalog)
    category_ids = _provider_category_ids(catalog)
    return [
        {
            "id": ids[service.slug],
            "provider_id": provider_id,
            "slug": service.slug,
            "name": service.name,
            "category_id": category_ids.get(service.category),
            "pricing_code": service.pricing_code,
            "docs_url": service.docs_url,
            "icon_key": service.icon_key,
            "lifecycle": ServiceLifecycle.GA,
        }
        for service in catalog.taxonomy.services
    ]


def _rows_canonical_categories(catalog: CatalogSet) -> list[dict[str, Any]]:
    return [
        {
            "id": category.id,
            "name": category.name,
            "parent_id": category.parent,
            "sort_order": category.sort_order,
        }
        for category in catalog.canonical.canonical_categories
    ]


def _rows_canonical_kinds(catalog: CatalogSet) -> list[dict[str, Any]]:
    return [
        {
            "id": kind.id,
            "category_id": kind.category,
            "name": kind.name,
            "is_container": kind.is_container,
            "description": kind.description,
            "icon_key": kind.icon_key,
        }
        for kind in catalog.canonical.canonical_kinds
    ]


def _rows_category_mappings(catalog: CatalogSet) -> list[dict[str, Any]]:
    ids = _provider_category_ids(catalog)
    return [
        {
            "provider_category_id": ids[category.slug],
            "canonical_category_id": category.canonical,
        }
        for category in catalog.taxonomy.provider_categories
    ]


def _schema_version_id(catalog: CatalogSet, type_key: str) -> UUID:
    provider = catalog.taxonomy.provider
    return catalog_id("resource_schema_versions", f"{provider.id}/{type_key}/{catalog.source_version}")


def _rows_resource_types(catalog: CatalogSet, assembled: dict[str, AssembledKind]) -> list[dict[str, Any]]:
    provider_id = catalog.taxonomy.provider.id
    services = _service_ids(catalog)
    rows = []
    for type_key, kind in sorted(assembled.items()):
        definition = kind.definition
        rows.append(
            {
                "id": catalog_id("resource_types", f"{provider_id}/{type_key}"),
                "provider_id": provider_id,
                "service_id": services[definition.metadata.service],
                "type_key": type_key,
                "native_type": None,
                "display_name": definition.metadata.display_name,
                "scope_level": definition.metadata.scope_level,
                "role": ResourceRole(kind.role),
                "is_container": definition.placement.container,
                "latest_schema_version_id": _schema_version_id(catalog, type_key),
            }
        )
    return rows


def _rows_schema_versions(catalog: CatalogSet, assembled: dict[str, AssembledKind]) -> list[dict[str, Any]]:
    provider = catalog.taxonomy.provider
    now = utcnow()
    rows = []
    for type_key, kind in sorted(assembled.items()):
        rows.append(
            {
                "id": _schema_version_id(catalog, type_key),
                "resource_type_id": catalog_id("resource_types", f"{provider.id}/{type_key}"),
                "source": f"{_SCHEMA_SOURCE}:{provider.iac_namespaces[0]}",
                "source_version": catalog.source_version,
                "kind_version": kind.definition.metadata.version,
                "json_schema": kind.schema,
                "defaults": kind.defaults,
                "ui_hints": kind.ui_hints,
                "required_attrs": kind.required_attrs,
                "schema_hash": kind.schema_hash,
                "created_at": now,
            }
        )
    return rows


def _rows_attributes(
    catalog: CatalogSet, assembled: dict[str, AssembledKind]
) -> dict[UUID, list[dict[str, Any]]]:
    provider_id = catalog.taxonomy.provider.id
    by_kind: dict[UUID, list[dict[str, Any]]] = {}
    for type_key, kind in sorted(assembled.items()):
        type_id = catalog_id("resource_types", f"{provider_id}/{type_key}")
        replacements = set(kind.definition.replace_on)
        rows = []
        for attribute in kind.attributes:
            path = str(attribute["path"])
            rows.append(
                {
                    "resource_type_id": type_id,
                    "path": path,
                    "value_type": str(attribute["value_type"]),
                    "default_value": kind.defaults.get(path),
                    "sensitive": bool(attribute["sensitive"]),
                    "forces_replacement": path in replacements,
                    "canonical_attribute_id": None,
                    "transform": None,
                }
            )
        by_kind[type_id] = rows
    return by_kind


def _rows_kind_mappings(assembled: dict[str, AssembledKind]) -> list[dict[str, Any]]:
    return [
        {
            "canonical_kind_id": kind.definition.metadata.canonical_kind,
            "resource_type_id": catalog_id(
                "resource_types", f"{kind.definition.metadata.provider}/{type_key}"
            ),
            "fidelity": MappingFidelity.EXACT,
            "notes": None,
        }
        for type_key, kind in sorted(assembled.items())
    ]


def _type_id(catalog: CatalogSet, type_key: str) -> UUID:
    return catalog_id("resource_types", f"{catalog.taxonomy.provider.id}/{type_key}")


def _rows_containment(catalog: CatalogSet, assembled: dict[str, AssembledKind]) -> list[dict[str, Any]]:
    rows = []
    for type_key, kind in sorted(assembled.items()):
        for parent in kind.definition.placement.allowed_parents:
            rows.append(
                {
                    "parent_type_id": _type_id(catalog, parent.kind),
                    "child_type_id": _type_id(catalog, type_key),
                    "via_attribute": parent.via or "",
                    "required": parent.required,
                    "preferred_where": None,
                }
            )
    return rows


@dataclass(frozen=True)
class _ConnectionRows:
    rules: list[dict[str, Any]]
    implementations: list[dict[str, Any]]


def _canonical_of(catalog: CatalogSet, type_key: str) -> str:
    return catalog.definitions[type_key].metadata.canonical_kind


def _rows_connections(catalog: CatalogSet, assembled: dict[str, AssembledKind]) -> _ConnectionRows:
    provider_id = catalog.taxonomy.provider.id
    rules: dict[UUID, dict[str, Any]] = {}
    implementations: list[dict[str, Any]] = []
    for type_key, kind in sorted(assembled.items()):
        definition = kind.definition
        sides: list[tuple[str, str, Any]] = []
        for side in definition.connections.outbound:
            if side.to is not None:
                sides.append((type_key, side.to, side))
        for side in definition.connections.inbound:
            if side.from_ is not None:
                sides.append((side.from_, type_key, side))
        for from_type, to_type, side in sides:
            for intent in side.intents:
                from_canonical = _canonical_of(catalog, from_type)
                to_canonical = _canonical_of(catalog, to_type)
                intent_value = intent.value if hasattr(intent, "value") else str(intent)
                rule_id = catalog_id("connection_rules", f"{from_canonical}|{to_canonical}|{intent_value}")
                rules[rule_id] = {
                    "id": rule_id,
                    "from_kind_id": from_canonical,
                    "to_kind_id": to_canonical,
                    "intent": intent,
                }
                implementations.append(
                    {
                        "id": catalog_id(
                            "connection_implementations",
                            f"{rule_id}|{provider_id}|{from_type}|{to_type}",
                        ),
                        "connection_rule_id": rule_id,
                        "provider_id": provider_id,
                        "from_type_id": _type_id(catalog, from_type),
                        "to_type_id": _type_id(catalog, to_type),
                        "injects": {},
                        "default_actions": list(side.iam.get(intent_value, [])),
                        "compiles": list(side.compiles),
                    }
                )
    # One implementation per (rule, provider, from, to): a kind may declare the same edge twice
    # with different action lists; merge them deterministically.
    merged: dict[UUID, dict[str, Any]] = {}
    for row in implementations:
        existing = merged.get(row["id"])
        if existing is None:
            merged[row["id"]] = row
            continue
        existing["default_actions"] = sorted(set(existing["default_actions"]) | set(row["default_actions"]))
        existing["compiles"] = sorted(set(existing["compiles"]) | set(row["compiles"]))
    ordered_rules = sorted(rules.values(), key=lambda row: str(row["id"]))
    ordered_impls = sorted(merged.values(), key=lambda row: str(row["id"]))
    return _ConnectionRows(rules=ordered_rules, implementations=ordered_impls)


def _rows_companions(catalog: CatalogSet, assembled: dict[str, AssembledKind]) -> list[dict[str, Any]]:
    rows = []
    for type_key, kind in sorted(assembled.items()):
        for companion in kind.definition.companions:
            rows.append(
                {
                    "id": catalog_id(
                        "companion_rules",
                        f"{type_key}|{companion.kind}|{companion.handle}",
                    ),
                    "owner_type_id": _type_id(catalog, type_key),
                    "companion_type_id": _type_id(catalog, companion.kind),
                    "handle_template": companion.handle,
                    "required": companion.required,
                    "condition": companion.when,
                    "config": dict(companion.config),
                    "hidden_by_default": companion.hidden,
                }
            )
    return rows


# --- database ---------------------------------------------------------------------------------


async def _upsert(
    conn: AsyncConnection,
    table: sa.Table,
    rows: Iterable[dict[str, Any]],
    index_elements: Sequence[str],
) -> int:
    payload = list(rows)
    if not payload:
        return 0
    stmt = insert(table).values(payload)
    preserve = {"created_at"}
    updatable = {
        column.name: stmt.excluded[column.name]
        for column in table.columns
        if column.name not in index_elements and column.name not in preserve
    }
    if not updatable:  # pure join table (e.g. category_mappings)
        await conn.execute(stmt.on_conflict_do_nothing(index_elements=list(index_elements)))
    else:
        await conn.execute(stmt.on_conflict_do_update(index_elements=list(index_elements), set_=updatable))
    return len(payload)


async def _prune(
    conn: AsyncConnection,
    table: sa.Table,
    key_columns: Sequence[str],
    keep: set[tuple[Any, ...]],
) -> int:
    existing = (await conn.execute(sa.select(*[table.c[name] for name in key_columns]))).all()
    orphans = [row for row in existing if tuple(row) not in keep]
    for row in orphans:
        conditions = [table.c[name] == value for name, value in zip(key_columns, row, strict=True)]
        await conn.execute(sa.delete(table).where(sa.and_(*conditions)))
    return len(orphans)


async def _assert_icons_exist(conn: AsyncConnection, icons: set[str]) -> None:
    if not icons:
        return
    present = set(
        (await conn.execute(sa.select(m.IconRow.key).where(m.IconRow.key.in_(sorted(icons))))).scalars()
    )
    missing = sorted(icons - present)
    if missing:
        raise CatalogSeedError([f"icon keys not found in catalog.icons: {', '.join(missing)}"])


def _validate_replacements(assembled: dict[str, AssembledKind]) -> list[str]:
    errors: list[str] = []
    for type_key, kind in assembled.items():
        paths = {row["path"] for row in kind.attributes}
        for path in kind.definition.replace_on:
            if path not in paths:
                errors.append(f"{type_key}: replaceOn {path!r} is not an attribute")
    return errors


async def seed_catalog(
    engine: AsyncEngine,
    catalog: CatalogSet,
    *,
    prune: bool = False,
    check_icons: bool = True,
) -> SeedReport:
    errors = validate_catalogset(catalog)
    assembled = assemble_all(catalog)
    errors.extend(_validate_replacements(assembled))
    if errors:
        raise CatalogSeedError(errors)

    report = SeedReport()
    connections = _rows_connections(catalog, assembled)

    async with engine.begin() as conn:
        if check_icons:
            icons = {kind.definition.metadata.icon for kind in assembled.values()}
            icons |= {service.icon_key for service in catalog.taxonomy.services if service.icon_key}
            icons |= {kind.icon_key for kind in catalog.canonical.canonical_kinds if kind.icon_key}
            await _assert_icons_exist(conn, icons)

        report.counts["providers"] = await _upsert(
            conn, _table(m.CloudProviderRow), _rows_provider(catalog), ["id"]
        )
        report.counts["scope_levels"] = await _upsert(
            conn, _table(m.ScopeLevelRow), _rows_scope_levels(catalog), ["provider_id", "id"]
        )
        report.counts["regions"] = await _upsert(
            conn, _table(m.RegionRow), _rows_regions(catalog), ["provider_id", "code"]
        )
        report.counts["provider_categories"] = await _upsert(
            conn, _table(m.ProviderCategoryRow), _rows_provider_categories(catalog), ["id"]
        )
        report.counts["services"] = await _upsert(conn, _table(m.ServiceRow), _rows_services(catalog), ["id"])
        report.counts["canonical_categories"] = await _upsert(
            conn, _table(m.CanonicalCategoryRow), _rows_canonical_categories(catalog), ["id"]
        )
        report.counts["canonical_kinds"] = await _upsert(
            conn, _table(m.CanonicalKindRow), _rows_canonical_kinds(catalog), ["id"]
        )
        report.counts["resource_types"] = await _upsert(
            conn, _table(m.ResourceTypeRow), _rows_resource_types(catalog, assembled), ["id"]
        )
        report.counts["resource_schema_versions"] = await _upsert(
            conn, _table(m.ResourceSchemaVersionRow), _rows_schema_versions(catalog, assembled), ["id"]
        )

        attribute_rows = _rows_attributes(catalog, assembled)
        attributes_table = _table(m.ResourceAttributeRow)
        total_attributes = 0
        for type_id, rows in attribute_rows.items():
            total_attributes += await _upsert(conn, attributes_table, rows, ["resource_type_id", "path"])
            stale = attributes_table.delete().where(
                sa.and_(
                    attributes_table.c.resource_type_id == type_id,
                    attributes_table.c.path.not_in([row["path"] for row in rows]),
                )
            )
            await conn.execute(stale)
        report.counts["resource_attributes"] = total_attributes

        report.counts["kind_mappings"] = await _upsert(
            conn,
            _table(m.KindMappingRow),
            _rows_kind_mappings(assembled),
            ["canonical_kind_id", "resource_type_id"],
        )
        report.counts["category_mappings"] = await _upsert(
            conn,
            _table(m.CategoryMappingRow),
            _rows_category_mappings(catalog),
            ["provider_category_id", "canonical_category_id"],
        )
        containment = _rows_containment(catalog, assembled)
        report.counts["containment_rules"] = await _upsert(
            conn, _table(m.ContainmentRuleRow), containment, ["parent_type_id", "child_type_id"]
        )
        report.counts["connection_rules"] = await _upsert(
            conn, _table(m.ConnectionRuleRow), connections.rules, ["id"]
        )
        report.counts["connection_implementations"] = await _upsert(
            conn, _table(m.ConnectionImplementationRow), connections.implementations, ["id"]
        )
        report.counts["companion_rules"] = await _upsert(
            conn, _table(m.CompanionRuleRow), _rows_companions(catalog, assembled), ["id"]
        )

        if prune:
            report.pruned["containment_rules"] = await _prune(
                conn,
                _table(m.ContainmentRuleRow),
                ["parent_type_id", "child_type_id"],
                {(row["parent_type_id"], row["child_type_id"]) for row in containment},
            )
            report.pruned["connection_rules"] = await _prune(
                conn,
                _table(m.ConnectionRuleRow),
                ["id"],
                {(row["id"],) for row in connections.rules},
            )
            report.pruned["connection_implementations"] = await _prune(
                conn,
                _table(m.ConnectionImplementationRow),
                ["id"],
                {(row["id"],) for row in connections.implementations},
            )
            report.pruned["companion_rules"] = await _prune(
                conn,
                _table(m.CompanionRuleRow),
                ["id"],
                {(row["id"],) for row in _rows_companions(catalog, assembled)},
            )
    return report


def dump_schema_hashes(assembled: dict[str, AssembledKind]) -> str:
    return json.dumps({name: kind.schema_hash for name, kind in assembled.items()}, indent=2, sort_keys=True)

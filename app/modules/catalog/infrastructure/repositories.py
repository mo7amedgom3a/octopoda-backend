"""Repository implementations of the domain ports."""

from collections import defaultdict
from dataclasses import replace
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity
from app.modules.catalog.domain.entities import Icon, IconVariant
from app.modules.catalog.domain.repositories import (
    IconFilter,
    IconWithVariants,
    KindConnectionRecord,
    KindFilter,
    KindParentRecord,
    KindRecord,
)
from app.modules.catalog.infrastructure.models import (
    CanonicalKindRow,
    CompanionRuleRow,
    ConnectionImplementationRow,
    ConnectionRuleRow,
    ContainmentRuleRow,
    IconRow,
    IconVariantRow,
    KindMappingRow,
    ProviderCategoryRow,
    ResourceSchemaVersionRow,
    ResourceTypeRow,
    ServiceRow,
)


class SqlIconRepository:
    """Reads ``catalog.icons`` + ``catalog.icon_variants`` (global, read-mostly)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find(self, flt: IconFilter, *, after_key: str | None, limit: int) -> list[IconWithVariants]:
        stmt = sa.select(IconRow).order_by(IconRow.key).limit(limit)
        if flt.provider_id:
            stmt = stmt.where(IconRow.provider_id == flt.provider_id)
        if flt.icon_set:
            stmt = stmt.where(IconRow.icon_set == flt.icon_set)
        if flt.category:
            stmt = stmt.where(IconRow.category == flt.category)
        if flt.search:
            pattern = f"%{flt.search.strip()}%"
            stmt = stmt.where(
                sa.or_(
                    IconRow.name.ilike(pattern),
                    IconRow.service_name.ilike(pattern),
                    IconRow.key.ilike(pattern),
                )
            )
        if after_key:
            stmt = stmt.where(IconRow.key > after_key)
        icons = list((await self._session.scalars(stmt)).all())
        return await self._with_variants(icons)

    async def get_by_key(self, key: str) -> IconWithVariants | None:
        row = await self._session.scalar(sa.select(IconRow).where(IconRow.key == key))
        if row is None:
            return None
        return (await self._with_variants([row]))[0]

    async def _with_variants(self, icons: list[IconRow]) -> list[IconWithVariants]:
        if not icons:
            return []
        ids = [i.id for i in icons]
        rows = await self._session.scalars(
            sa.select(IconVariantRow)
            .where(IconVariantRow.icon_id.in_(ids))
            .order_by(IconVariantRow.size, IconVariantRow.theme)
        )
        by_icon: dict[UUID, list[IconVariant]] = defaultdict(list)
        for v in rows:
            by_icon[v.icon_id].append(to_entity(IconVariant, v))
        return [IconWithVariants(to_entity(Icon, i), by_icon[i.id]) for i in icons]


class SqlKindRepository:
    """Read model over ``catalog.resource_types`` + the latest schema version + rules.

    Uses Core selects (not string SQL) so JSONB columns are decoded with their declared type.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # -- columns shared by find/get -------------------------------------------------------------
    @staticmethod
    def _base_select(*extra: sa.ColumnElement[Any]) -> sa.Select[Any]:
        rt = ResourceTypeRow.__table__
        service = ServiceRow.__table__
        category = ProviderCategoryRow.__table__
        version = ResourceSchemaVersionRow.__table__
        mapping = KindMappingRow.__table__
        canonical = CanonicalKindRow.__table__
        latest_mapping = (
            sa.select(mapping.c.canonical_kind_id)
            .where(mapping.c.resource_type_id == rt.c.id)
            .order_by(mapping.c.canonical_kind_id)
            .limit(1)
            .lateral("latest_mapping")
        )
        columns: list[sa.ColumnElement[Any]] = [
            rt.c.id,
            rt.c.type_key,
            rt.c.display_name,
            rt.c.provider_id,
            rt.c.scope_level,
            rt.c.role,
            rt.c.is_container,
            service.c.slug.label("service"),
            category.c.slug.label("category"),
            version.c.kind_version,
            version.c.source_version,
            version.c.required_attrs,
            version.c.defaults,
            version.c.ui_hints,
            version.c.schema_hash,
            latest_mapping.c.canonical_kind_id,
            canonical.c.icon_key.label("canonical_icon"),
            service.c.icon_key.label("service_icon"),
            version.c.ui_hints.op("->>")("icon").label("kind_icon"),
            *extra,
        ]
        return (
            sa.select(*columns)
            .select_from(rt)
            .join(service, service.c.id == rt.c.service_id)
            .outerjoin(category, category.c.id == service.c.category_id)
            .outerjoin(version, version.c.id == rt.c.latest_schema_version_id)
            .outerjoin(latest_mapping, sa.true())
            .outerjoin(canonical, canonical.c.id == latest_mapping.c.canonical_kind_id)
        )

    @staticmethod
    def _record(row: sa.Row[Any], *, json_schema: dict[str, Any] | None) -> KindRecord:
        mapping = row._mapping
        icon_key = mapping["kind_icon"] or mapping["service_icon"] or mapping["canonical_icon"]
        return KindRecord(
            type_key=mapping["type_key"],
            display_name=mapping["display_name"],
            provider_id=mapping["provider_id"],
            service=mapping["service"],
            category=mapping["category"],
            canonical_kind=mapping["canonical_kind_id"],
            scope_level=mapping["scope_level"],
            role=str(mapping["role"]),
            is_container=mapping["is_container"],
            kind_version=mapping["kind_version"] or 1,
            source_version=mapping["source_version"] or "",
            schema_version=mapping["schema_hash"] or "",
            required_attrs=list(mapping["required_attrs"] or []),
            defaults=dict(mapping["defaults"] or {}),
            ui_hints=dict(mapping["ui_hints"] or {}),
            json_schema=json_schema,
            schema_hash=mapping["schema_hash"],
            icon_key=icon_key,
        )

    async def find(self, flt: KindFilter, *, after_key: str | None, limit: int) -> list[KindRecord]:
        rt = ResourceTypeRow.__table__
        service = ServiceRow.__table__
        category = ProviderCategoryRow.__table__
        version = ResourceSchemaVersionRow.__table__
        stmt = self._base_select().where(rt.c.provider_id == flt.provider_id)
        if flt.category:
            stmt = stmt.where(category.c.slug == flt.category)
        if flt.canonical_kind:
            stmt = stmt.where(
                sa.select(KindMappingRow.__table__.c.canonical_kind_id)
                .where(KindMappingRow.__table__.c.resource_type_id == rt.c.id)
                .scalar_subquery()
                == flt.canonical_kind
            )
        if flt.shape:
            stmt = stmt.where(version.c.ui_hints.op("->>")("shape") == flt.shape)
        if flt.search:
            pattern = f"%{flt.search.strip()}%"
            stmt = stmt.where(sa.or_(rt.c.type_key.ilike(pattern), rt.c.display_name.ilike(pattern)))
        if after_key:
            stmt = stmt.where(rt.c.type_key > after_key)
        stmt = stmt.order_by(rt.c.type_key).limit(limit)
        rows = (await self._session.execute(stmt)).all()
        del service
        return [self._record(row, json_schema=None) for row in rows]

    async def get(self, type_key: str) -> KindRecord | None:
        rt = ResourceTypeRow.__table__
        version = ResourceSchemaVersionRow.__table__
        stmt = (
            self._base_select(version.c.json_schema)
            .where(rt.c.provider_id == "aws", rt.c.type_key == type_key)
            .limit(1)
        )
        row = (await self._session.execute(stmt)).first()
        if row is None:
            return None
        record = self._record(row, json_schema=dict(row._mapping["json_schema"] or {}))
        type_id = row._mapping["id"]
        del rt
        return replace(
            record,
            parents=await self._parents(type_id),
            companions=await self._companions(type_id),
            connections=await self._connections(type_id),
        )

    async def _parents(self, type_id: UUID) -> list[KindParentRecord]:
        rules = ContainmentRuleRow.__table__
        parent = ResourceTypeRow.__table__.alias("parent")
        stmt = (
            sa.select(parent.c.type_key, rules.c.via_attribute, rules.c.required)
            .select_from(rules)
            .join(parent, parent.c.id == rules.c.parent_type_id)
            .where(rules.c.child_type_id == type_id)
            .order_by(parent.c.type_key, rules.c.via_attribute)
        )
        rows = (await self._session.execute(stmt)).all()
        return [KindParentRecord(kind=row[0], via=row[1], required=bool(row[2])) for row in rows]

    async def _companions(self, type_id: UUID) -> list[str]:
        rules = CompanionRuleRow.__table__
        companion = ResourceTypeRow.__table__.alias("companion")
        stmt = (
            sa.select(companion.c.type_key)
            .select_from(rules)
            .join(companion, companion.c.id == rules.c.companion_type_id)
            .where(rules.c.owner_type_id == type_id)
            .order_by(companion.c.type_key)
        )
        return list((await self._session.scalars(stmt)).all())

    async def _connections(self, type_id: UUID) -> list[KindConnectionRecord]:
        impl = ConnectionImplementationRow.__table__
        rule = ConnectionRuleRow.__table__
        outbound_type = ResourceTypeRow.__table__.alias("outbound_type")
        inbound_type = ResourceTypeRow.__table__.alias("inbound_type")
        outbound = (
            sa.select(
                sa.literal("outbound").label("direction"),
                outbound_type.c.type_key.label("kind"),
                rule.c.intent,
                impl.c.default_actions,
                impl.c.compiles,
            )
            .select_from(impl)
            .join(rule, rule.c.id == impl.c.connection_rule_id)
            .join(outbound_type, outbound_type.c.id == impl.c.to_type_id)
            .where(impl.c.from_type_id == type_id)
        )
        inbound = (
            sa.select(
                sa.literal("inbound").label("direction"),
                inbound_type.c.type_key.label("kind"),
                rule.c.intent,
                impl.c.default_actions,
                impl.c.compiles,
            )
            .select_from(impl)
            .join(rule, rule.c.id == impl.c.connection_rule_id)
            .join(inbound_type, inbound_type.c.id == impl.c.from_type_id)
            .where(impl.c.to_type_id == type_id)
        )
        rows = (await self._session.execute(outbound.union_all(inbound))).all()
        grouped: dict[tuple[str, str], dict[str, set[str]]] = defaultdict(
            lambda: {"intents": set(), "actions": set(), "compiles": set()}
        )
        for row in rows:
            bucket = grouped[(row.direction, row.kind)]
            bucket["intents"].add(str(row.intent))
            bucket["actions"].update(row.default_actions or [])
            bucket["compiles"].update(row.compiles or [])
        return [
            KindConnectionRecord(
                direction=direction,
                kind=kind,
                intents=sorted(values["intents"]),
                actions=sorted(values["actions"]),
                compiles=sorted(values["compiles"]),
            )
            for (direction, kind), values in sorted(grouped.items())
        ]

    async def icon_object_keys(self, keys: list[str]) -> dict[str, str]:
        if not keys:
            return {}
        stmt = (
            sa.select(IconRow.key, IconVariantRow.object_key)
            .join(IconVariantRow, IconVariantRow.icon_id == IconRow.id)
            .where(IconRow.key.in_(keys))
            .order_by(
                IconRow.key,
                sa.case((IconVariantRow.theme == "default", 0), else_=1),
                IconVariantRow.size.desc(),
            )
        )
        resolved: dict[str, str] = {}
        for key, object_key in (await self._session.execute(stmt)).all():
            resolved.setdefault(key, object_key)
        return resolved

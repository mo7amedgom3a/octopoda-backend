"""Query objects and read handlers."""

from app.modules.catalog.application.dto import IconDTO, IconPage, IconVariantDTO
from app.modules.catalog.domain.icons import IconTheme
from app.modules.catalog.domain.repositories import (
    IconFilter,
    IconRepository,
    IconWithVariants,
    KindFilter,
    KindRecord,
    KindRepository,
)
from app.modules.catalog.ports.inbound import (
    KindConnectionDTO,
    KindDTO,
    KindPage,
    KindParentDTO,
)

MAX_PAGE = 500


class IconQueries:
    """Read side for catalog icons. URLs are built from the configured CDN base URL; the catalog
    stores object keys only, so moving from r2.dev to a custom domain is a config change."""

    def __init__(self, repo: IconRepository, cdn_base_url: str | None) -> None:
        self._repo = repo
        self._base = cdn_base_url.rstrip("/") if cdn_base_url else None

    async def list_icons(self, flt: IconFilter, *, cursor: str | None, limit: int) -> IconPage:
        limit = max(1, min(limit, MAX_PAGE))
        items = await self._repo.find(flt, after_key=cursor, limit=limit + 1)
        page, more = items[:limit], len(items) > limit
        return IconPage(
            data=[self._dto(i) for i in page],
            next_cursor=page[-1].icon.key if more and page else None,
        )

    async def get_icon(self, key: str) -> IconDTO | None:
        found = await self._repo.get_by_key(key)
        return self._dto(found) if found else None

    def _url(self, object_key: str) -> str | None:
        return f"{self._base}/{object_key}" if self._base else None

    def _dto(self, item: IconWithVariants) -> IconDTO:
        icon = item.icon
        variants = [
            IconVariantDTO(
                size=v.size,
                theme=v.theme.value,
                object_key=v.object_key,
                url=self._url(v.object_key),
                bytes=v.bytes,
                sha256=v.sha256,
            )
            for v in item.variants
        ]
        defaults = [v for v in variants if v.theme == IconTheme.DEFAULT.value] or variants
        primary = max(defaults, key=lambda v: v.size) if defaults else None
        return IconDTO(
            id=icon.id,
            key=icon.key,
            name=icon.name,
            provider=icon.provider_id,
            icon_set=icon.icon_set.value,
            slug=icon.slug,
            category=icon.category,
            category_name=icon.category_name,
            service_name=icon.service_name,
            prefix=icon.storage_prefix,
            source_prefix=icon.source_prefix,
            release=icon.release,
            url=primary.url if primary else None,
            variants=variants,
        )


MAX_KIND_PAGE = 500


class KindQueries:
    """Read side for resource kinds. Resolves icon keys to CDN URLs with one extra query."""

    def __init__(self, repo: KindRepository, cdn_base_url: str | None) -> None:
        self._repo = repo
        self._base = cdn_base_url.rstrip("/") if cdn_base_url else None

    async def list_kinds(
        self,
        *,
        provider: str = "aws",
        category: str | None = None,
        shape: str | None = None,
        canonical_kind: str | None = None,
        search: str | None = None,
        cursor: str | None = None,
        limit: int = 100,
    ) -> KindPage:
        limit = max(1, min(limit, MAX_KIND_PAGE))
        records = await self._repo.find(
            KindFilter(
                provider_id=provider,
                category=category,
                shape=shape,
                canonical_kind=canonical_kind,
                search=search,
            ),
            after_key=cursor,
            limit=limit + 1,
        )
        page, more = records[:limit], len(records) > limit
        urls = await self._icon_urls(page)
        return KindPage(
            data=[self._dto(record, urls) for record in page],
            next_cursor=page[-1].type_key if more and page else None,
        )

    async def get_kind(self, type_key: str) -> KindDTO | None:
        record = await self._repo.get(type_key)
        if record is None:
            return None
        urls = await self._icon_urls([record])
        return self._dto(record, urls)

    async def _icon_urls(self, records: list[KindRecord]) -> dict[str, str]:
        if self._base is None:
            return {}
        keys = sorted({record.icon_key for record in records if record.icon_key})
        object_keys = await self._repo.icon_object_keys(keys)
        return {key: f"{self._base}/{object_key}" for key, object_key in object_keys.items()}

    def _dto(self, record: KindRecord, urls: dict[str, str]) -> KindDTO:
        return KindDTO(
            type_key=record.type_key,
            display_name=record.display_name,
            provider=record.provider_id,
            service=record.service,
            category=record.category,
            canonical_kind=record.canonical_kind,
            scope_level=record.scope_level,
            role=record.role,
            is_container=record.is_container,
            kind_version=record.kind_version,
            source_version=record.source_version,
            icon_key=record.icon_key,
            icon_url=urls.get(record.icon_key) if record.icon_key else None,
            required_attrs=record.required_attrs,
            defaults=record.defaults,
            ui_hints=record.ui_hints,
            allowed_parents=[parent.kind for parent in record.parents],
            parents=[
                KindParentDTO(kind=parent.kind, via=parent.via, required=parent.required)
                for parent in record.parents
            ],
            companions=record.companions,
            connections=[
                KindConnectionDTO(
                    direction=connection.direction,
                    kind=connection.kind,
                    intents=connection.intents,
                    actions=connection.actions,
                    compiles=connection.compiles,
                )
                for connection in record.connections
            ],
            json_schema=record.json_schema,
            network=dict(record.ui_hints.get("network") or {}),
        )

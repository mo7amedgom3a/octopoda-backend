"""Query objects and read handlers."""

from app.modules.catalog.application.dto import IconDTO, IconPage, IconVariantDTO
from app.modules.catalog.domain.icons import IconTheme
from app.modules.catalog.domain.repositories import IconFilter, IconRepository, IconWithVariants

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

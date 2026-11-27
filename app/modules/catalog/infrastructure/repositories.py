"""Repository implementations of the domain ports."""

from collections import defaultdict
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity
from app.modules.catalog.domain.entities import Icon, IconVariant
from app.modules.catalog.domain.repositories import IconFilter, IconWithVariants
from app.modules.catalog.infrastructure.models import IconRow, IconVariantRow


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

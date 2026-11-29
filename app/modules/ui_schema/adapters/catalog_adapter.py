"""`KindReader` over the catalog port."""

from app.modules.catalog.ports.inbound import CatalogPort
from app.modules.ui_schema.ports.outbound import KindView


class CatalogKindReader:
    def __init__(self, catalog: CatalogPort) -> None:
        self._catalog = catalog
        self._cache: dict[str, KindView | None] = {}

    async def get(self, type_key: str) -> KindView | None:
        if type_key not in self._cache:
            kind = await self._catalog.get_kind(type_key)
            self._cache[type_key] = (
                KindView(
                    type_key=kind.type_key,
                    display_name=kind.display_name,
                    shape=str(kind.ui_hints.get("shape") or ""),
                    icon_url=kind.icon_url,
                    is_container=kind.is_container,
                    defaults=kind.defaults,
                    json_schema=kind.json_schema,
                    ui_hints=kind.ui_hints,
                )
                if kind is not None
                else None
            )
        return self._cache[type_key]

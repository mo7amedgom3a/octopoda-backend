"""`KindReader`/`KindCatalog` over the catalog port."""

from app.modules.catalog.ports.inbound import CatalogPort, KindDTO
from app.modules.ui_schema.ports.outbound import KindView

_PAGE = 100


class CatalogKindReader:
    def __init__(self, catalog: CatalogPort) -> None:
        self._catalog = catalog
        self._cache: dict[str, KindView | None] = {}
        self._all: list[KindView] | None = None

    async def get(self, type_key: str) -> KindView | None:
        if type_key not in self._cache:
            kind = await self._catalog.get_kind(type_key)
            self._cache[type_key] = _view(kind) if kind is not None else None
        return self._cache[type_key]

    async def all(self) -> list[KindView]:
        if self._all is None:
            kinds: list[KindView] = []
            cursor: str | None = None
            while True:
                page = await self._catalog.list_kinds(cursor=cursor, limit=_PAGE)
                # List items omit parents/schemas; ``get`` is cached per request.
                for item in page.data:
                    view = await self.get(item.type_key)
                    if view is not None:
                        kinds.append(view)
                cursor = page.next_cursor
                if not cursor:
                    break
            self._all = kinds
        return self._all


def _view(kind: KindDTO) -> KindView:
    connections: dict[str, tuple[str, ...]] = {}
    for rule in kind.connections:
        if rule.direction == "outbound":
            connections[rule.kind] = tuple(sorted({*connections.get(rule.kind, ()), *rule.intents}))
    return KindView(
        type_key=kind.type_key,
        display_name=kind.display_name,
        shape=str(kind.ui_hints.get("shape") or ""),
        icon_url=kind.icon_url,
        is_container=kind.is_container,
        defaults=kind.defaults,
        json_schema=kind.json_schema,
        ui_hints=kind.ui_hints,
        allowed_parents=tuple(kind.allowed_parents),
        connections=connections,
        companions=tuple(kind.companions),
    )

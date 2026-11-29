"""`CatalogKindLookup` over the catalog's inbound port (`app.modules.catalog.ports.inbound`).

The adapter is the only place allowed to import another module's contract. It caches per instance,
i.e. per request, so a 50-op change set with one kind costs one catalog query.
"""

from app.modules.catalog.ports.inbound import CatalogPort, KindDTO
from app.modules.warehouse.domain.catalog import ConnectionRuleSnapshot, KindSnapshot


class CatalogKindLookupAdapter:
    def __init__(self, catalog: CatalogPort) -> None:
        self._catalog = catalog
        self._cache: dict[str, KindSnapshot | None] = {}

    async def get(self, type_key: str) -> KindSnapshot | None:
        if type_key not in self._cache:
            kind = await self._catalog.get_kind(type_key)
            self._cache[type_key] = _snapshot(kind) if kind is not None else None
        return self._cache[type_key]


def _snapshot(kind: KindDTO) -> KindSnapshot:
    return KindSnapshot(
        type_key=kind.type_key,
        canonical_kind=kind.canonical_kind,
        category=kind.category,
        kind_version=kind.kind_version,
        allowed_parents=tuple(kind.allowed_parents),
        connections=tuple(
            ConnectionRuleSnapshot(
                direction=connection.direction,
                kind=connection.kind,
                intents=tuple(connection.intents),
                actions=tuple(connection.actions),
            )
            for connection in kind.connections
        ),
        companions=tuple(kind.companions),
        required_attrs=tuple(kind.required_attrs),
        json_schema=kind.json_schema,
    )

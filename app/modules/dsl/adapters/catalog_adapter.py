"""``DslCatalog`` over the catalog's inbound port.

``list_kinds`` omits ``json_schema``, so each kind is fetched once with ``get_kind``; the result is
cached per adapter instance (one request).
"""

from collections.abc import Mapping
from typing import Any

from app.modules.catalog.ports.inbound import CatalogPort, KindDTO
from app.modules.dsl.domain.kinds import ConnectionRule, DslKind

_PAGE = 100


class CatalogKindsAdapter:
    def __init__(self, catalog: CatalogPort) -> None:
        self._catalog = catalog
        self._cache: list[DslKind] | None = None

    async def kinds(self) -> list[DslKind]:
        if self._cache is None:
            keys: list[str] = []
            cursor: str | None = None
            while True:
                page = await self._catalog.list_kinds(cursor=cursor, limit=_PAGE)
                keys += [kind.type_key for kind in page.data]
                cursor = page.next_cursor
                if not cursor:
                    break
            kinds: list[DslKind] = []
            for key in keys:
                dto = await self._catalog.get_kind(key)
                if dto is not None:
                    kinds.append(to_dsl_kind(dto))
            self._cache = kinds
        return self._cache


def to_dsl_kind(kind: KindDTO) -> DslKind:
    schema: Mapping[str, Any] = kind.json_schema or {}
    properties = {
        name: dict(prop)
        for name, prop in (schema.get("properties") or {}).items()
        if isinstance(prop, Mapping)
    }
    return DslKind(
        type_key=kind.type_key,
        properties=properties,
        closed=schema.get("additionalProperties") is False,
        defaults=dict(kind.defaults),
        allowed_parents=frozenset(kind.allowed_parents),
        outbound=tuple(
            ConnectionRule(
                target=connection.kind,
                intents=frozenset(connection.intents),
                actions=frozenset(connection.actions),
            )
            for connection in kind.connections
            if connection.direction == "outbound"
        ),
        companions=frozenset(kind.companions),
        enums={
            name: tuple(prop["enum"])
            for name, prop in properties.items()
            if isinstance(prop.get("enum"), list)
        },
        is_container=kind.is_container,
        display_name=kind.display_name,
    )


__all__ = ["CatalogKindsAdapter", "to_dsl_kind"]

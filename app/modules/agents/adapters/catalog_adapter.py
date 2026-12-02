"""``CatalogBackend`` over the catalog's inbound port."""

from app.modules.agents.ports.outbound import JsonDict
from app.modules.catalog.ports.inbound import CatalogPort, KindDTO


class CatalogKindsBackend:
    def __init__(self, catalog: CatalogPort) -> None:
        self._catalog = catalog

    async def list_kinds(self) -> list[JsonDict]:
        page = await self._catalog.list_kinds(limit=200)
        return [
            {
                "typeKey": kind.type_key,
                "displayName": kind.display_name,
                "category": kind.category,
                "isContainer": kind.is_container,
                "allowedParents": list(kind.allowed_parents),
                # The authoring contract: the design model needs required/defaults/companions and
                # the allowed edges, not just the parents (one call, not a get_kind per kind).
                "requiredAttrs": list(kind.required_attrs),
                "defaults": dict(kind.defaults),
                "companions": list(kind.companions),
                "connections": [
                    {
                        "direction": rule.direction,
                        "kind": rule.kind,
                        "intents": list(rule.intents),
                    }
                    for rule in kind.connections
                ],
            }
            for kind in page.data
        ]

    async def get_kind(self, type_key: str) -> JsonDict | None:
        kind = await self._catalog.get_kind(type_key)
        return _kind(kind) if kind is not None else None


def _kind(kind: KindDTO) -> JsonDict:
    return {
        "typeKey": kind.type_key,
        "displayName": kind.display_name,
        "isContainer": kind.is_container,
        "allowedParents": list(kind.allowed_parents),
        "defaults": dict(kind.defaults),
        "requiredAttrs": list(kind.required_attrs),
        "companions": list(kind.companions),
        "connections": [
            {"direction": rule.direction, "kind": rule.kind, "intents": list(rule.intents)}
            for rule in kind.connections
        ],
    }


__all__ = ["CatalogKindsBackend"]

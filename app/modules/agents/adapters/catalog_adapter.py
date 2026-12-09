"""``CatalogBackend`` over the catalog's inbound port."""

from collections.abc import Mapping
from typing import Any

from app.modules.agents.ports.outbound import JsonDict
from app.modules.catalog.ports.inbound import CatalogPort, KindDTO

#: Settable in the schema but never authored: identity, provider-managed, or operational noise.
_HIDDEN_ATTRIBUTES = frozenset({"id", "tags_all", "timeouts", "region"})


class CatalogKindsBackend:
    def __init__(self, catalog: CatalogPort) -> None:
        self._catalog = catalog
        # (type key, kind version, provider version) -> attribute names; the list omits schemas.
        self._attributes: dict[tuple[str, int, str], str] = {}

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
                # The closed attribute set: the DSL rejects any other key (OCTO_DSL_SEM_UNKNOWN_KEY).
                "attributes": await self._attribute_names(kind),
                # Where it lives: the questions stay in get_kind / placement_options (size).
                "network": {
                    key: value for key, value in kind.network.items() if key in {"scope", "summary", "reach"}
                },
            }
            for kind in page.data
        ]

    async def _attribute_names(self, kind: KindDTO) -> str:
        key = (kind.type_key, kind.kind_version, kind.source_version)
        if key not in self._attributes:
            full = kind if kind.json_schema is not None else await self._catalog.get_kind(kind.type_key)
            self._attributes[key] = attribute_names((full.json_schema if full else None) or {})
        return self._attributes[key]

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
        # Where it lives (global / region / vpc / subnet), how it is reached, and what to ask.
        "network": dict(kind.network),
    }


def attribute_names(schema: Mapping[str, Any]) -> str:
    """Top-level input names, compact: ``name[]`` is a list of objects, ``name{}`` an object."""
    names: list[str] = []
    for name, prop in (schema.get("properties") or {}).items():
        if name in _HIDDEN_ATTRIBUTES or not isinstance(prop, Mapping):
            continue
        items = prop.get("items")
        if prop.get("type") == "array" and isinstance(items, Mapping) and items.get("type") == "object":
            names.append(f"{name}[]")
        elif prop.get("type") == "object":
            names.append(f"{name}{{}}")
        else:
            names.append(name)
    if schema.get("additionalProperties") is not False:
        names.append("*")
    return ", ".join(names)


__all__ = ["CatalogKindsBackend", "attribute_names"]

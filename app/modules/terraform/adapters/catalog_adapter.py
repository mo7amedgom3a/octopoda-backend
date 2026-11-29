"""``CatalogKinds`` over the catalog's inbound port, cached per run."""

from collections.abc import Iterable, Mapping

from app.modules.catalog.ports.inbound import CatalogPort, KindDTO
from app.modules.terraform.ports.outbound import EdgeRuleDTO, KindRule, ParentRuleDTO


class CatalogKindAdapter:
    """One catalog query per distinct type: a 50-resource plan with 12 types costs 12 reads."""

    def __init__(self, catalog: CatalogPort) -> None:
        self._catalog = catalog
        self._cache: dict[str, KindRule | None] = {}

    async def get(self, type_key: str) -> KindRule | None:
        if type_key not in self._cache:
            kind = await self._catalog.get_kind(type_key)
            self._cache[type_key] = _kind_rule(kind) if kind is not None else None
        return self._cache[type_key]

    async def many(self, type_keys: Iterable[str]) -> Mapping[str, KindRule | None]:
        return {type_key: await self.get(type_key) for type_key in sorted(set(type_keys))}


def _kind_rule(kind: KindDTO) -> KindRule:
    return KindRule(
        type_key=kind.type_key,
        canonical_kind=kind.canonical_kind,
        parents=tuple(
            ParentRuleDTO(kind=parent.kind, via=parent.via, required=parent.required)
            for parent in kind.parents
        )
        or tuple(ParentRuleDTO(kind=parent, via=None) for parent in kind.allowed_parents),
        companions=tuple(kind.companions),
        connections=tuple(
            EdgeRuleDTO(
                kind=connection.kind,
                intents=tuple(connection.intents),
                actions=tuple(connection.actions),
                compiles=tuple(connection.compiles),
            )
            for connection in kind.connections
            if connection.direction == "outbound"
        ),
        defaults=dict(kind.defaults),
        required_attrs=tuple(kind.required_attrs),
        schema=kind.json_schema,
    )


__all__ = ["CatalogKindAdapter"]

"""Public contract of this module: facade Protocol + DTOs other modules may import.

Other modules (warehouse, dsl, ui_schema, agents, mcp) depend on this file only — never on the
catalog's domain, application or infrastructure. The dataclasses are deliberately plain: they are
a transport shape, not the catalog's storage model.
"""

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class KindConnectionDTO:
    direction: str  # 'outbound' | 'inbound'
    kind: str  # the other resource type key
    intents: list[str]
    actions: list[str]
    compiles: list[str]


@dataclass(frozen=True, slots=True)
class KindParentDTO:
    """One allowed containment rule, including the child attribute that points at the parent.

    ``via`` is what an importer needs: a plan carries ``vpc_id`` / ``subnet_ids`` /
    ``vpc_config.subnet_ids``, not the parent's identity.
    """

    kind: str  # the parent type key
    via: str | None  # child attribute that references the parent
    required: bool


@dataclass(frozen=True, slots=True)
class KindDTO:
    """A resource kind and the contract needed to author and validate it."""

    type_key: str
    display_name: str
    provider: str
    service: str
    category: str | None
    canonical_kind: str | None
    scope_level: str
    role: str
    is_container: bool
    kind_version: int
    source_version: str
    icon_key: str | None
    icon_url: str | None
    required_attrs: list[str]
    defaults: dict[str, Any]
    ui_hints: dict[str, Any]
    allowed_parents: list[str] = field(default_factory=list)
    parents: list[KindParentDTO] = field(default_factory=list)
    companions: list[str] = field(default_factory=list)
    connections: list[KindConnectionDTO] = field(default_factory=list)
    # None on list responses: the full schema is large (tens of KB per kind).
    json_schema: dict[str, Any] | None = None
    #: Where the kind lives and how it is reached: ``{scope, summary?, reach?, questions[]}``.
    network: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class KindPage:
    data: list[KindDTO]
    next_cursor: str | None


class CatalogPort(Protocol):
    """Read access to the catalog for other modules (warehouse, dsl, ui_schema, agents, mcp)."""

    async def list_kinds(
        self,
        *,
        category: str | None = None,
        shape: str | None = None,
        search: str | None = None,
        cursor: str | None = None,
        limit: int = 100,
    ) -> KindPage: ...

    async def get_kind(self, type_key: str) -> KindDTO | None: ...

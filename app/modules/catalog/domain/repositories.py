"""Repository ports (Protocols) implemented in infrastructure."""

from dataclasses import dataclass, field
from typing import Any, Protocol

from app.modules.catalog.domain.entities import Icon, IconVariant
from app.modules.catalog.domain.icons import IconSet


@dataclass(frozen=True, slots=True)
class IconFilter:
    provider_id: str | None = None
    icon_set: IconSet | None = None
    category: str | None = None
    search: str | None = None  # matches name, service name, key


@dataclass(frozen=True, slots=True)
class IconWithVariants:
    icon: Icon
    variants: list[IconVariant]


class IconRepository(Protocol):
    async def find(self, flt: IconFilter, *, after_key: str | None, limit: int) -> list[IconWithVariants]: ...

    async def get_by_key(self, key: str) -> IconWithVariants | None: ...


# --- resource kinds (the catalog read model) -------------------------------------------------


@dataclass(frozen=True, slots=True)
class KindFilter:
    provider_id: str = "aws"
    category: str | None = None  # provider category slug
    shape: str | None = None  # container | node | hybrid
    canonical_kind: str | None = None
    search: str | None = None  # matches type_key and display_name


@dataclass(frozen=True, slots=True)
class KindConnectionRecord:
    direction: str  # 'outbound' | 'inbound'
    kind: str  # the other type key
    intents: list[str]
    actions: list[str]
    compiles: list[str]


@dataclass(frozen=True, slots=True)
class KindParentRecord:
    kind: str
    via: str | None
    required: bool


@dataclass(frozen=True, slots=True)
class KindRecord:
    """One resource kind with its current schema version. Relations are filled by ``get``."""

    type_key: str
    display_name: str
    provider_id: str
    service: str
    category: str | None
    canonical_kind: str | None
    scope_level: str
    role: str
    is_container: bool
    kind_version: int
    source_version: str
    schema_version: str
    required_attrs: list[str]
    defaults: dict[str, Any]
    ui_hints: dict[str, Any]
    json_schema: dict[str, Any] | None
    schema_hash: str | None
    icon_key: str | None
    parents: list[KindParentRecord] = field(default_factory=list)
    companions: list[str] = field(default_factory=list)
    connections: list[KindConnectionRecord] = field(default_factory=list)


class KindRepository(Protocol):
    async def find(self, flt: KindFilter, *, after_key: str | None, limit: int) -> list[KindRecord]: ...

    async def get(self, type_key: str) -> KindRecord | None: ...

    async def icon_object_keys(self, keys: list[str]) -> dict[str, str]: ...

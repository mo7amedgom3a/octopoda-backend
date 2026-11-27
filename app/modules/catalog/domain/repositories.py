"""Repository ports (Protocols) implemented in infrastructure."""

from dataclasses import dataclass
from typing import Protocol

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

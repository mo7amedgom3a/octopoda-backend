"""Data transfer objects returned by use cases."""

from dataclasses import dataclass
from datetime import date
from uuid import UUID


@dataclass(frozen=True, slots=True)
class IconVariantDTO:
    size: int
    theme: str
    object_key: str
    url: str | None  # None until ASSETS_CDN_BASE_URL is configured
    bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class IconDTO:
    id: UUID
    key: str
    name: str
    provider: str
    icon_set: str
    slug: str
    category: str | None
    category_name: str | None
    service_name: str | None
    prefix: str  # storage prefix shared by every variant
    source_prefix: str  # AWS naming prefix
    release: date
    url: str | None  # default variant: largest size, default theme
    variants: list[IconVariantDTO]


@dataclass(frozen=True, slots=True)
class IconPage:
    data: list[IconDTO]
    next_cursor: str | None

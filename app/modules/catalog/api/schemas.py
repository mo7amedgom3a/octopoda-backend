"""Pydantic request/response schemas (API contract, exported to OpenAPI)."""

from datetime import date
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class IconVariantOut(ApiModel):
    size: int
    theme: str
    object_key: str
    url: str | None
    bytes: int
    sha256: str


class IconOut(ApiModel):
    id: UUID
    key: str
    name: str
    provider: str
    icon_set: str
    slug: str
    category: str | None
    category_name: str | None
    service_name: str | None
    prefix: str
    source_prefix: str
    release: date
    url: str | None
    variants: list[IconVariantOut]


class IconPageOut(ApiModel):
    data: list[IconOut]
    next_cursor: str | None

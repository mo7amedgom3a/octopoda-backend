"""Pydantic request/response schemas (API contract, exported to OpenAPI)."""

from datetime import date
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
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


class KindConnectionOut(ApiModel):
    direction: str
    kind: str
    intents: list[str]
    actions: list[str]
    compiles: list[str]


class KindSummaryOut(ApiModel):
    """Palette-sized payload: everything needed to draw a kind, nothing that bloats the list."""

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
    #: Where it lives: global | region | vpc | subnet.
    network_scope: str | None = None
    shape: str | None = None
    default_size: dict[str, int] | None = None
    color: dict[str, str] | None = None


class KindParentOut(ApiModel):
    """An allowed parent and the child attribute that references it (``via``)."""

    kind: str
    via: str | None = None
    required: bool = False


class KindOut(KindSummaryOut):
    defaults: dict[str, Any]
    ui_hints: dict[str, Any]
    allowed_parents: list[str]
    parents: list[KindParentOut]
    companions: list[str]
    connections: list[KindConnectionOut]
    json_schema: dict[str, Any] | None
    #: Placement knowledge: ``{scope, summary, reach, questions: [{id, prompt, when, options}]}``.
    network: dict[str, Any] = Field(default_factory=dict)


class KindPageOut(ApiModel):
    data: list[KindSummaryOut]
    next_cursor: str | None

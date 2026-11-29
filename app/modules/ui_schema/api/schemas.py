"""Pydantic schemas for the canvas document and the inspector form."""

from typing import Any

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class PointOut(ApiModel):
    x: float
    y: float


class SizeOut(ApiModel):
    width: float
    height: float


class EdgesOut(ApiModel):
    left: bool = True
    right: bool = True
    top: bool = True
    bottom: bool = True


class ColorOut(ApiModel):
    background: str | None = None
    border: str | None = None
    text: str | None = None


class UiLayoutOut(ApiModel):
    auto_margin: bool = True
    auto_padding: bool = True


class UiOut(ApiModel):
    edges: EdgesOut
    position: PointOut
    size: SizeOut
    color: ColorOut | None = None
    layout: UiLayoutOut
    collapsed: bool = False
    pinned: bool = False


class ParentOut(ApiModel):
    parent_id: str


class ChildrenOut(ApiModel):
    child_ids: list[str]


class DynamicComponentOut(ApiModel):
    id: str
    type: str
    ui: UiOut
    resource: dict[str, Any]
    parent: ParentOut | None = None
    children: ChildrenOut | None = None
    version: str
    handle: str
    name: str
    kind: str
    icon_url: str | None = None
    is_container: bool = False
    lifecycle: str


class ConnectionOut(ApiModel):
    id: str
    from_id: str
    to_id: str
    intent: str
    label: str


class ViewOut(ApiModel):
    architecture_id: str
    view_id: str
    revision: int
    components: list[DynamicComponentOut]
    connections: list[ConnectionOut]
    viewport: dict[str, Any]


class FormSchemaOut(ApiModel):
    type_key: str
    display_name: str
    icon_url: str | None = None
    shape: str | None = None
    json_schema: dict[str, Any]
    fields: dict[str, Any]
    field_order: list[str]
    groups: list[Any]
    defaults: dict[str, Any]

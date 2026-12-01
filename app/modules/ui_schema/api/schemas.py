"""Pydantic schemas for the canvas document and the inspector form."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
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


class PaddingOut(ApiModel):
    top: float = 48
    right: float = 24
    bottom: float = 24
    left: float = 24


class UiLayoutOut(ApiModel):
    auto_margin: bool = True
    auto_padding: bool = True
    margin: float = 24
    padding: PaddingOut = Field(default_factory=PaddingOut)
    source: Literal["auto", "stored", "catalog"] = "stored"


class UiOut(ApiModel):
    edges: EdgesOut
    position: PointOut
    absolute_position: PointOut | None = None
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


class ViewDiagnosticOut(ApiModel):
    code: str
    level: str
    message: str
    component_id: str | None = None


class ViewOut(ApiModel):
    schema_version: str = "2026-11-30"
    architecture_id: str
    view_id: str
    revision: int
    layout_mode: Literal["auto", "stored"] = "auto"
    layout_revision: int = 0
    layout_hash: str | None = None
    bounds: dict[str, float] = Field(default_factory=dict)
    components: list[DynamicComponentOut]
    connections: list[ConnectionOut]
    viewport: dict[str, Any]
    diagnostics: list[ViewDiagnosticOut] = Field(default_factory=list)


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

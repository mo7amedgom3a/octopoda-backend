"""Pydantic request/response schemas for layout (API contract, exported to OpenAPI).

``nodes`` and ``edges`` are the domain documents themselves: they are open JSONB, validated by
``NodeLayout``/``EdgeLayout``, and the API must not invent a second shape for them.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.modules.layout.domain.value_objects import EdgeLayout, Lens, NodeLayout, Viewport


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class ApiInput(ApiModel):
    model_config = ConfigDict(extra="forbid")


class LayoutOut(ApiModel):
    architecture_id: str
    view_id: str
    user_id: str | None = None
    shared: bool
    lens: Lens
    revision: int
    viewport: Viewport
    nodes: dict[str, NodeLayout]
    edges: dict[str, EdgeLayout]
    hidden: list[str]
    updated_at: datetime


class PutLayoutIn(ApiInput):
    """Every field is optional: omitted means "keep what is stored" (a debounced drag saves nodes)."""

    lens: Lens | None = None
    viewport: Viewport | None = None
    nodes: dict[str, NodeLayout] | None = None
    edges: dict[str, EdgeLayout] | None = None
    hidden: list[str] | None = Field(default=None, max_length=10_000)

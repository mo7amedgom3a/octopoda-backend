"""Layout entity: one document per architecture view (shared, or per user). LWW, separate revision."""

from datetime import datetime
from uuid import UUID

from pydantic import Field

from app.modules.layout.domain.value_objects import EdgeLayout, Lens, NodeLayout, Viewport
from app.shared.clock import utcnow
from app.shared.entity import Entity


class LayoutDocument(Entity):
    org_id: UUID
    architecture_id: UUID
    view_id: str = "default"
    user_id: UUID | None = None  # None = the shared layout
    lens: Lens = Lens.ARCHITECT
    revision: int = 0  # layout revision; never touches the graph revision
    viewport: Viewport = Field(default_factory=Viewport)
    nodes: dict[str, NodeLayout] = {}  # keyed by component id
    edges: dict[str, EdgeLayout] = {}  # keyed by connection id
    hidden: list[str] = []
    updated_by: UUID | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

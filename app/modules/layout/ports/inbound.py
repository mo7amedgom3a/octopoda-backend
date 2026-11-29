"""Public contract of the layout module.

``ui_schema`` asks one question: *where is this node on that view?* It reads the shared layout (the
one a team sees) and never the per-user overrides.
"""

from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class LayoutDTO:
    architecture_id: UUID
    view_id: str
    revision: int
    lens: str
    viewport: dict[str, Any] = field(default_factory=dict)
    nodes: dict[str, Any] = field(default_factory=dict)
    edges: dict[str, Any] = field(default_factory=dict)
    hidden: list[str] = field(default_factory=list)


class LayoutPort(Protocol):
    async def get_layout(
        self, org_id: UUID, architecture_id: UUID, view_id: str = "default"
    ) -> LayoutDTO | None: ...

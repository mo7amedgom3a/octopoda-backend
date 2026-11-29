"""`LayoutReader` over the layout port (the shared layout only)."""

from uuid import UUID

from app.modules.layout.ports.inbound import LayoutPort
from app.modules.ui_schema.ports.outbound import LayoutView


class LayoutReaderAdapter:
    def __init__(self, layouts: LayoutPort) -> None:
        self._layouts = layouts

    async def layout(self, org_id: UUID, architecture_id: UUID, view_id: str) -> LayoutView | None:
        shared = await self._layouts.get_layout(org_id, architecture_id, view_id)
        if shared is None:
            return None
        return LayoutView(nodes=shared.nodes, edges=shared.edges, viewport=shared.viewport)

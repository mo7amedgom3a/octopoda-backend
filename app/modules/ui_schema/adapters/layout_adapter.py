"""`LayoutReader` over the layout port (the shared layout only)."""

from uuid import UUID

from app.modules.layout.ports.inbound import LayoutPort, NodePlacement
from app.modules.ui_schema.ports.outbound import LayoutView, Placement
from app.shared.authz import ActorContext


class LayoutReaderAdapter:
    def __init__(self, layouts: LayoutPort) -> None:
        self._layouts = layouts

    async def layout(self, org_id: UUID, architecture_id: UUID, view_id: str) -> LayoutView | None:
        shared = await self._layouts.get_layout(org_id, architecture_id, view_id)
        if shared is None:
            return None
        return LayoutView(
            nodes=shared.nodes,
            edges=shared.edges,
            viewport=shared.viewport,
            revision=shared.revision,
        )


class LayoutWriterAdapter:
    def __init__(self, layouts: LayoutPort) -> None:
        self._layouts = layouts

    async def place(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        view_id: str,
        placements: dict[str, Placement],
    ) -> int:
        return await self._layouts.merge_nodes(
            actor,
            org_id=org_id,
            project_id=project_id,
            architecture_id=architecture_id,
            view_id=view_id,
            placements={
                node_id: NodePlacement(x=p.x, y=p.y, width=p.width, height=p.height, pinned=p.pinned)
                for node_id, p in placements.items()
            },
        )

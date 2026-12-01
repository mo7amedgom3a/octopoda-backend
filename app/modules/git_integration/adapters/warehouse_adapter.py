"""Head graph and proposal preview through the warehouse's inbound port."""

from uuid import UUID

from app.modules.git_integration.ports.outbound import GraphNode
from app.modules.warehouse.ports.inbound import GraphDTO, WarehousePort


class WarehouseRepoGraphReader:
    def __init__(self, warehouse: WarehousePort) -> None:
        self._warehouse = warehouse

    async def head(self, org_id: UUID, architecture_id: UUID) -> list[GraphNode]:
        graph = await self._warehouse.get_graph(org_id, architecture_id)
        return _nodes(graph) if graph is not None else []

    async def proposal(self, org_id: UUID, proposal_id: UUID) -> list[GraphNode] | None:
        preview = await self._warehouse.proposal_preview(org_id, proposal_id)
        return _nodes(preview.graph) if preview is not None else None


def _nodes(graph: GraphDTO) -> list[GraphNode]:
    return [
        GraphNode(
            id=str(component.id),
            handle=component.handle,
            kind=component.kind,
            overrides=dict(component.overrides or {}),
            addresses=tuple(
                str(ref["address"])
                for ref in component.source_refs or []
                if isinstance(ref, dict) and ref.get("address")
            ),
        )
        for component in graph.components.values()
    ]


__all__ = ["WarehouseRepoGraphReader"]

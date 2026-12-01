"""`GraphReader` over the warehouse port."""

from uuid import UUID

from app.modules.ui_schema.ports.outbound import GraphEdge, GraphNode, GraphSnapshot
from app.modules.warehouse.ports.inbound import WarehousePort


class WarehouseGraphReader:
    def __init__(self, warehouse: WarehousePort) -> None:
        self._warehouse = warehouse

    async def snapshot(self, org_id: UUID, architecture_id: UUID) -> GraphSnapshot | None:
        graph = await self._warehouse.get_graph(org_id, architecture_id)
        if graph is None:
            return None
        return GraphSnapshot(
            architecture_id=graph.architecture_id,
            revision=graph.revision,
            nodes={
                subject_id: GraphNode(
                    id=subject_id,
                    handle=component.handle,
                    name=component.name,
                    kind=component.kind,
                    parent_id=component.parent_id,
                    overrides=component.overrides,
                    injected=component.injected,
                    lifecycle=component.lifecycle,
                    owned_by_id=component.owned_by_id,
                )
                for subject_id, component in graph.components.items()
            },
            edges={
                subject_id: GraphEdge(
                    id=subject_id,
                    from_id=edge.from_id,
                    to_id=edge.to_id,
                    intent=edge.intent,
                    actions=tuple(edge.actions),
                    protocol=edge.protocol,
                    port=edge.port,
                )
                for subject_id, edge in graph.connections.items()
            },
        )

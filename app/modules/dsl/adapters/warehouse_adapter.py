"""``DslGraphReader.head`` and ``DslValidator`` over the warehouse's inbound port."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from app.modules.dsl.domain.graph import GraphComponent, GraphEdge, GraphModel
from app.modules.warehouse.ports.inbound import GraphDTO, WarehousePort


class WarehouseDslAdapter:
    def __init__(self, warehouse: WarehousePort) -> None:
        self._warehouse = warehouse

    async def head(self, org_id: UUID, architecture_id: UUID) -> GraphModel | None:
        graph = await self._warehouse.get_graph(org_id, architecture_id)
        return to_graph_model(graph) if graph is not None else None

    async def validate(
        self, org_id: UUID, architecture_id: UUID, ops: Sequence[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        result = await self._warehouse.validate(org_id, architecture_id, ops)
        return [dict(issue) for issue in result.issues]


def to_graph_model(graph: GraphDTO) -> GraphModel:
    return GraphModel(
        components=[
            GraphComponent(
                id=str(component.id),
                handle=component.handle,
                kind=component.kind,
                parent_id=str(component.parent_id) if component.parent_id else None,
                owned_by_id=str(component.owned_by_id) if component.owned_by_id else None,
                overrides=dict(component.overrides or {}),
            )
            for component in graph.components.values()
        ],
        edges=[
            GraphEdge(
                id=str(edge.id),
                from_id=str(edge.from_id),
                to_id=str(edge.to_id),
                intent=str(edge.intent),
                protocol=edge.protocol,
                port=edge.port,
                actions=tuple(edge.actions),
                config=dict(edge.config or {}),
            )
            for edge in graph.connections.values()
        ],
        revision=graph.revision,
    )


__all__ = ["WarehouseDslAdapter", "to_graph_model"]

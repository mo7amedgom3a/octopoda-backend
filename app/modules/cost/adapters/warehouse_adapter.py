"""``ArchitectureGraphSource`` over the warehouse's inbound port.

Effective config follows the canvas: ``overrides`` (what the user set), then ``injected`` (values
connections generate). Ids are rendered as public ``cmp_…``/``edg_…`` ids.
"""

from uuid import UUID

from app.core.ids import IdPrefix, encode
from app.modules.cost.ports.outbound import ArchitectureGraphDTO, GraphEdgeDTO, GraphNodeDTO
from app.modules.warehouse.ports.inbound import WarehousePort


def _cmp(value: UUID | None) -> str | None:
    return encode(IdPrefix.COMPONENT, value) if value is not None else None


class WarehouseGraphAdapter:
    def __init__(self, warehouse: WarehousePort) -> None:
        self._warehouse = warehouse

    async def load(self, org_id: UUID, architecture_id: UUID) -> ArchitectureGraphDTO | None:
        graph = await self._warehouse.get_graph(org_id, architecture_id)
        if graph is None:
            return None
        nodes = tuple(
            GraphNodeDTO(
                id=encode(IdPrefix.COMPONENT, c.id),
                handle=c.handle,
                name=c.name,
                kind=c.kind,
                parent_id=_cmp(c.parent_id),
                owner_id=_cmp(c.owned_by_id),
                config={**c.overrides, **c.injected},
                lifecycle=c.lifecycle,
            )
            for c in graph.components.values()
        )
        edges = tuple(
            GraphEdgeDTO(
                id=encode(IdPrefix.EDGE, e.id),
                from_id=encode(IdPrefix.COMPONENT, e.from_id),
                to_id=encode(IdPrefix.COMPONENT, e.to_id),
                intent=e.intent,
                config=dict(e.config),
            )
            for e in graph.connections.values()
        )
        return ArchitectureGraphDTO(revision=graph.revision, nodes=nodes, edges=edges)

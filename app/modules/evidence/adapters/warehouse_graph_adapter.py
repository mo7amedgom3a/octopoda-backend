"""``ProposalGraphSource`` over the warehouse port: current graph + a dry-run proposal graph."""

from uuid import UUID

from app.modules.evidence.ports.outbound import (
    ProposalGraph,
    ProposalGraphSource,
    VersionComponent,
    VersionConnection,
    VersionGraph,
)
from app.modules.warehouse.ports.inbound import GraphDTO, WarehousePort


def _graph(dto: GraphDTO) -> VersionGraph:
    return VersionGraph(
        version_id=dto.architecture_id,
        architecture_id=dto.architecture_id,
        graph_revision=dto.revision,
        graph_hash="",
        components=tuple(
            VersionComponent(
                id=component.id,
                handle=component.handle,
                name=component.name or component.handle,
                kind=component.kind,
                parent_id=component.parent_id,
                owner_id=component.owned_by_id,
                overrides=dict(component.overrides),
            )
            for component in dto.components.values()
        ),
        connections=tuple(
            VersionConnection(
                id=edge.id,
                from_id=edge.from_id,
                to_id=edge.to_id,
                intent=edge.intent,
                config=dict(edge.config),
            )
            for edge in dto.connections.values()
        ),
    )


class WarehouseProposalGraphSource:
    def __init__(self, warehouse: WarehousePort) -> None:
        self._warehouse = warehouse

    async def current(self, org_id: UUID, architecture_id: UUID) -> VersionGraph | None:
        dto = await self._warehouse.get_graph(org_id, architecture_id)
        return _graph(dto) if dto is not None else None

    async def preview(self, org_id: UUID, proposal_id: UUID) -> ProposalGraph | None:
        preview = await self._warehouse.proposal_preview(org_id, proposal_id)
        if preview is None:
            return None
        return ProposalGraph(
            proposal_id=preview.proposal_id,
            architecture_id=preview.architecture_id,
            base_revision=preview.base_revision,
            graph=_graph(preview.graph),
        )


__all__ = ["ProposalGraphSource", "WarehouseProposalGraphSource"]

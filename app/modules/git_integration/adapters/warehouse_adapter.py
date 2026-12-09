"""Head graph and proposal preview through the warehouse's inbound port."""

from uuid import UUID

from app.modules.git_integration.ports.outbound import AppliedProposal, GraphNode
from app.modules.warehouse.ports.inbound import GraphDTO, ImportAcceptPort, WarehousePort
from app.shared.vocabulary import ActorRef, ActorType


class WarehouseRepoGraphReader:
    def __init__(self, warehouse: WarehousePort) -> None:
        self._warehouse = warehouse

    async def head(self, org_id: UUID, architecture_id: UUID) -> list[GraphNode]:
        graph = await self._warehouse.get_graph(org_id, architecture_id)
        return _nodes(graph) if graph is not None else []

    async def proposal(self, org_id: UUID, proposal_id: UUID) -> list[GraphNode] | None:
        preview = await self._warehouse.proposal_preview(org_id, proposal_id)
        return _nodes(preview.graph) if preview is not None else None


class WarehouseImportApplier:
    """``ProposalApplier`` over the warehouse's ``ImportAcceptPort`` (system actor, origin import)."""

    def __init__(self, accept: ImportAcceptPort) -> None:
        self._accept = accept

    async def accept(
        self,
        org_id: UUID,
        architecture_id: UUID,
        proposal_id: UUID,
        *,
        repository: str,
        since_revision: int | None,
    ) -> AppliedProposal:
        outcome = await self._accept.accept_import(
            org_id,
            architecture_id,
            proposal_id,
            actor=ActorRef(type=ActorType.SYSTEM, id="git-auto-apply", name=f"git:{repository}"[:200]),
            since_revision=since_revision,
        )
        return AppliedProposal(
            applied=outcome.applied,
            version_id=outcome.version_id,
            reason=outcome.reason,
            message=outcome.message,
            paths=outcome.paths,
        )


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


class WarehouseOpenProposals:
    """``OpenProposals`` over the warehouse port (what a held or conflicting merge still waits on)."""

    def __init__(self, warehouse: WarehousePort) -> None:
        self._warehouse = warehouse

    async def open_ids(self, org_id: UUID, architecture_id: UUID) -> set[UUID]:
        found = await self._warehouse.open_proposals(org_id, architecture_id, limit=25)
        return {UUID(str(item["id"])) for item in found}


__all__ = ["WarehouseImportApplier", "WarehouseOpenProposals", "WarehouseRepoGraphReader"]

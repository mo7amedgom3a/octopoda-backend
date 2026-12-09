"""``ArchitectureGraphSource`` over the warehouse's inbound port.

Effective config follows the canvas: ``overrides`` (what the user set), then ``injected`` (values
connections generate). Ids are rendered as public ``cmp_…``/``edg_…`` ids.
"""

from typing import Any
from uuid import UUID

from app.core.ids import IdPrefix, encode
from app.modules.cost.ports.outbound import (
    ArchitectureGraphDTO,
    GraphEdgeDTO,
    GraphNodeDTO,
    ProposalRefDTO,
)
from app.modules.warehouse.ports.inbound import ProposalDraft, WarehousePort
from app.shared.authz import ActorContext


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


class WarehouseScenarioProposer:
    """``ScenarioProposer``: a cost scenario's config changes become a proposal, never a write."""

    def __init__(self, warehouse: WarehousePort) -> None:
        self._warehouse = warehouse

    async def propose(
        self,
        actor: Any,
        org_id: UUID,
        architecture_id: UUID,
        *,
        base_revision: int,
        title: str,
        rationale: str,
        ops: list[dict[str, Any]],
    ) -> ProposalRefDTO | None:
        if not isinstance(actor, ActorContext):
            return None
        reference = await self._warehouse.propose(
            actor,
            org_id,
            architecture_id,
            ProposalDraft(
                base_revision=base_revision,
                title=title,
                ops=ops,
                source="cost",
                rationale=rationale,
            ),
        )
        if reference is None:
            return None
        return ProposalRefDTO(proposal_id=reference.proposal_id, change_set_id=reference.change_set_id)

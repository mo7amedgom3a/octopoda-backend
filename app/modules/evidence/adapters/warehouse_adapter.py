"""``FixProposer`` over the warehouse's inbound port.

A finding fix is only ever a **proposal**: the warehouse validates the ops, builds the diff and a
human accepts it. Evidence never writes graph tables.
"""

from typing import Any
from uuid import UUID

from app.modules.evidence.ports.outbound import ProposalRefDTO
from app.modules.warehouse.ports.inbound import ProposalDraft, WarehousePort
from app.shared.authz import ActorContext


class WarehouseFixProposer:
    def __init__(self, warehouse: WarehousePort) -> None:
        self._warehouse = warehouse

    async def propose_fix(
        self,
        actor: Any,
        org_id: UUID,
        architecture_id: UUID,
        *,
        title: str,
        rationale: str | None,
        ops: list[dict[str, Any]],
    ) -> ProposalRefDTO | None:
        if not isinstance(actor, ActorContext):
            return None
        graph = await self._warehouse.get_graph(org_id, architecture_id)
        if graph is None:
            return None
        reference = await self._warehouse.propose(
            actor,
            org_id,
            architecture_id,
            ProposalDraft(
                base_revision=graph.revision,
                title=title,
                ops=ops,
                source="agent",
                rationale=rationale,
            ),
        )
        if reference is None:
            return None
        return ProposalRefDTO(
            proposal_id=reference.proposal_id,
            change_set_id=reference.change_set_id,
        )


__all__ = ["WarehouseFixProposer"]

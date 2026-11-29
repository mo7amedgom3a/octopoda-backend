"""``WarehouseProposals`` over the warehouse's inbound port.

The importer may only *propose*: ``propose`` is the single write, and the warehouse derives
``origin=import`` and authority ``terraform`` from ``source="terraform-import"``.
"""

from typing import Any
from uuid import UUID

from app.modules.terraform.ports.outbound import ProposalRefDTO
from app.modules.warehouse.ports.inbound import ProposalDraft, ProposalRef, WarehousePort
from app.shared.authz import ActorContext

TERRAFORM_SOURCE = "terraform-import"


class WarehouseAdapter:
    def __init__(self, warehouse: WarehousePort) -> None:
        self._warehouse = warehouse

    async def head_revision(self, org_id: UUID, architecture_id: UUID) -> int | None:
        graph = await self._warehouse.get_graph(org_id, architecture_id)
        return graph.revision if graph is not None else None

    async def propose(
        self,
        actor: ActorContext,
        org_id: UUID,
        architecture_id: UUID,
        *,
        base_revision: int,
        title: str,
        rationale: str | None,
        ops: list[dict[str, Any]],
    ) -> ProposalRefDTO | None:
        reference = await self._warehouse.propose(
            actor,
            org_id,
            architecture_id,
            ProposalDraft(
                base_revision=base_revision,
                title=title,
                ops=ops,
                source=TERRAFORM_SOURCE,
                rationale=rationale,
            ),
        )
        return _reference(reference)

    async def proposal_for_change_set(self, org_id: UUID, change_set_id: UUID) -> ProposalRefDTO | None:
        return _reference(await self._warehouse.proposal_for_change_set(org_id, change_set_id))


def _reference(reference: ProposalRef | None) -> ProposalRefDTO | None:
    if reference is None:
        return None
    return ProposalRefDTO(
        proposal_id=reference.proposal_id,
        change_set_id=reference.change_set_id,
        status=reference.status,
    )


__all__ = ["TERRAFORM_SOURCE", "WarehouseAdapter"]

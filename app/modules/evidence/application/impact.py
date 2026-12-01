"""Proposal impact: price the current graph and the proposal's dry-run graph.

Cost is exact: both graphs go through the same in-house cost engine with the same region/profile.
A findings delta needs a scan of the proposed HCL, which does not exist before apply; the response
says so explicitly instead of inventing a number.
"""

from dataclasses import dataclass
from uuid import UUID

from app.core.errors import NotFoundError
from app.modules.evidence.application.policy import ERROR_NOT_FOUND, require_read
from app.modules.evidence.ports.inbound import CostDeltaDTO
from app.modules.evidence.ports.outbound import (
    ArchitectureReader,
    ArchitectureScope,
    Pricer,
    ProposalGraphSource,
    VersionGraph,
)
from app.shared.authz import ActorContext


@dataclass(frozen=True, slots=True)
class ProposalImpactDTO:
    proposal_id: str
    architecture_id: UUID
    base_revision: int
    current_total_cents: int
    proposed_total_cents: int
    cost_delta_cents: int
    findings_delta: int | None
    findings_delta_status: str
    notes: tuple[str, ...]


class ProposalImpactService:
    def __init__(
        self,
        *,
        graphs: ProposalGraphSource,
        pricer: Pricer,
        architectures: ArchitectureReader,
    ) -> None:
        self._graphs = graphs
        self._pricer = pricer
        self._architectures = architectures

    async def cost_delta(self, org_id: UUID, proposal_id: UUID) -> CostDeltaDTO | None:
        """``CostDeltaPort``: the same comparison as ``impact`` for an already-authorized caller."""
        preview = await self._graphs.preview(org_id, proposal_id)
        if preview is None:
            return None
        scope = await self._architectures.scope(org_id, preview.architecture_id)
        current = await self._graphs.current(org_id, preview.architecture_id)
        if scope is None or current is None:
            return None
        current_cents = await self._price(current, scope)
        proposed_cents = await self._price(preview.graph, scope)
        return CostDeltaDTO(
            current_cents=current_cents,
            proposed_cents=proposed_cents,
            delta_cents=proposed_cents - current_cents,
        )

    async def _price(self, graph: VersionGraph, scope: ArchitectureScope) -> int:
        """An empty graph (the first import into a fresh architecture) costs nothing; the engine
        refuses to price zero services, so it is not asked."""
        if not graph.components:
            return 0
        return _cents(await self._pricer.estimate(graph, provider=scope.provider, region=scope.region))

    async def impact(self, actor: ActorContext, proposal_id: UUID) -> ProposalImpactDTO:
        require_read(actor)
        preview = await self._graphs.preview(actor.org_id, proposal_id)
        if preview is None:
            raise NotFoundError("Proposal not found", code=ERROR_NOT_FOUND)
        scope = await self._architectures.scope(actor.org_id, preview.architecture_id)
        if scope is None:
            raise NotFoundError("Architecture not found", code=ERROR_NOT_FOUND)
        current = await self._graphs.current(actor.org_id, preview.architecture_id)
        if current is None:
            raise NotFoundError("Architecture not found", code=ERROR_NOT_FOUND)
        current_cents = await self._price(current, scope)
        proposed_cents = await self._price(preview.graph, scope)
        return ProposalImpactDTO(
            proposal_id=str(preview.proposal_id),
            architecture_id=preview.architecture_id,
            base_revision=preview.base_revision,
            current_total_cents=current_cents,
            proposed_total_cents=proposed_cents,
            cost_delta_cents=proposed_cents - current_cents,
            findings_delta=None,
            findings_delta_status="requires_scan",
            notes=(
                "Cost compares the live graph with the proposal's planned graph.",
                "A findings delta requires scanning the proposed HCL; it is not computed before apply.",
            ),
        )


def _cents(priced: object) -> int:
    lines = getattr(priced, "lines", ())
    micros = sum(getattr(line, "monthly_micros", 0) for line in lines)
    return (micros + 5_000) // 10_000


__all__ = ["ProposalImpactDTO", "ProposalImpactService"]

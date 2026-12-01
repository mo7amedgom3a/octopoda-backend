"""Proposal impact: cost delta from the current vs planned graph, honest findings status."""

from datetime import date
from uuid import UUID, uuid4

import pytest

from app.core.errors import NotFoundError
from app.modules.evidence.application.impact import ProposalImpactService
from app.modules.evidence.ports.outbound import (
    ArchitectureScope,
    PricedEstimate,
    PricedLine,
    ProposalGraph,
    VersionComponent,
    VersionGraph,
)
from app.shared.authz import ActorContext, Role, scopes_for_role
from app.shared.vocabulary import ActorRef, ActorType, Provider


def actor() -> ActorContext:
    return ActorContext(
        actor=ActorRef(type=ActorType.USER, id="usr_1"),
        org_id=uuid4(),
        org_slug="acme",
        role=Role.ENGINEER,
        scopes=scopes_for_role(Role.ENGINEER),
    )


def graph(revision: int, micros: int) -> VersionGraph:
    return VersionGraph(
        version_id=uuid4(),
        architecture_id=uuid4(),
        graph_revision=revision,
        graph_hash=f"h{revision}",
        components=(
            VersionComponent(id=uuid4(), handle=f"c{revision}", name="c", kind="aws_lambda_function"),
        ),
        connections=(),
    )


class FakeGraphs:
    def __init__(self, current: VersionGraph, proposed: VersionGraph) -> None:
        self.current_graph = current
        self.proposed = proposed

    async def current(self, org_id: UUID, architecture_id: UUID) -> VersionGraph:
        return self.current_graph

    async def preview(self, org_id: UUID, proposal_id: UUID) -> ProposalGraph:
        return ProposalGraph(
            proposal_id=proposal_id,
            architecture_id=self.proposed.architecture_id,
            base_revision=1,
            graph=self.proposed,
        )


class FakePricer:
    async def estimate(self, graph: VersionGraph, *, provider, region) -> PricedEstimate:
        micros = 10_000 if graph.graph_revision == 1 else 25_000
        return PricedEstimate(
            lines=(
                PricedLine(
                    service_id=str(graph.components[0].id),
                    label="line",
                    category="compute",
                    monthly_micros=micros,
                    quantity=1,
                    unit="Hrs",
                    unit_price=1,
                    formula="",
                    is_hidden=False,
                    hint=None,
                    sku=None,
                    rule=None,
                ),
            ),
            unpriced=(),
            assumptions=(),
            currency="USD",
            region="us-east-1",
            profile="growth",
            price_book_version="pb",
            price_date=date(2026, 11, 25),
            hidden_total_micros=0,
            hints=(),
        )


class FakeArchitectures:
    async def scope(self, org_id: UUID, architecture_id: UUID) -> ArchitectureScope:
        return ArchitectureScope(project_id=uuid4(), provider=Provider.AWS, region="us-east-1")


async def test_impact_reports_cost_delta_and_requires_a_scan_for_findings() -> None:
    current, proposed = graph(1, 0), graph(2, 0)
    svc = ProposalImpactService(
        graphs=FakeGraphs(current, proposed),
        pricer=FakePricer(),
        architectures=FakeArchitectures(),
    )
    result = await svc.impact(actor(), uuid4())

    assert result.current_total_cents == 1
    assert result.proposed_total_cents == 3
    assert result.cost_delta_cents == 2
    assert result.findings_delta is None
    assert result.findings_delta_status == "requires_scan"


class MissingGraphs:
    async def current(self, *args):
        return None

    async def preview(self, *args):
        return None


async def test_missing_proposal_is_404() -> None:
    svc = ProposalImpactService(
        graphs=MissingGraphs(), pricer=FakePricer(), architectures=FakeArchitectures()
    )
    with pytest.raises(NotFoundError):
        await svc.impact(actor(), uuid4())

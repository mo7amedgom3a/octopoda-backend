"""Cost snapshot: cents arithmetic, unallocated cost, assumptions and hidden totals."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

from app.modules.evidence.application.cost_snapshot import build_cost_snapshot
from app.modules.evidence.domain.value_objects import CostBasis
from app.modules.evidence.ports.outbound import (
    PricedEstimate,
    PricedLine,
    UnpricedService,
    VersionComponent,
    VersionGraph,
)


def line(service_id: str, micros: int, *, label: str = "line", hidden: bool = False) -> PricedLine:
    return PricedLine(
        service_id=service_id,
        label=label,
        category="compute",
        monthly_micros=micros,
        quantity=Decimal("730"),
        unit="Hrs",
        unit_price=Decimal("0.05"),
        formula="730 Hrs x $0.05/Hrs",
        is_hidden=hidden,
        hint="use a gateway endpoint" if hidden else None,
        sku="AmazonEC2/instance.t3.micro",
        rule="nat_processing" if hidden else None,
    )


def priced(component: str, *lines: PricedLine) -> PricedEstimate:
    return PricedEstimate(
        lines=lines,
        unpriced=(UnpricedService(service_id="unknown", type_key="aws_x", reason="no model"),),
        assumptions=("prices as of the rate card",),
        currency="USD",
        region="us-east-1",
        profile="growth",
        price_book_version="pb_test",
        price_date=date(2026, 11, 25),
        hidden_total_micros=sum(item.monthly_micros for item in lines if item.is_hidden),
        hints=("use a gateway endpoint",),
    )


def graph(component: str) -> VersionGraph:
    return VersionGraph(
        version_id=uuid4(),
        architecture_id=uuid4(),
        graph_revision=2,
        graph_hash="hash",
        components=(
            VersionComponent(
                id=uuid4(),
                handle="api",
                name="api",
                kind="aws_lambda_function",
            ),
        ),
        connections=(),
    )


def test_cents_sum_to_total_and_unallocated_is_visible() -> None:
    version = graph("x")
    mapped = str(version.components[0].id)
    priced_estimate = priced(
        mapped,
        line(mapped, 15_000, hidden=True),
        line("not-a-component", 15_000),
    )
    estimate, lines = build_cost_snapshot(
        priced_estimate,
        version,
        org_id=uuid4(),
        architecture_id=uuid4(),
        version_id=uuid4(),
        run_id=uuid4(),
        evidence_id=uuid4(),
    )

    assert estimate.total_cents == 3
    assert sum(item.monthly_cents for item in lines) == estimate.total_cents
    assert estimate.unallocated_cents == 1
    # The residual lands on the (hidden) largest line, so hidden cents equals the sum of the
    # hidden line cents rather than a separately rounded hidden total.
    assert estimate.assumptions.hidden_cents == sum(
        item.monthly_cents for item in lines if item.usage["hidden"]
    )
    assert estimate.basis is CostBasis.ESTIMATE
    assert estimate.price_date == date(2026, 11, 25)
    assert estimate.assumptions.profile == "growth"
    assert estimate.assumptions.hints == ["use a gateway endpoint"]


def test_rounding_residual_goes_to_the_largest_line() -> None:
    component = str(uuid4())
    graph_ = VersionGraph(
        version_id=uuid4(),
        architecture_id=uuid4(),
        graph_revision=1,
        graph_hash="hash",
        components=(VersionComponent(id=uuid4(), handle="api", name="api", kind="aws_lambda_function"),),
        connections=(),
    )
    priced_estimate = priced(
        component,
        line(str(graph_.components[0].id), 5_000),
        line(str(graph_.components[0].id), 5_000),
    )
    estimate, lines = build_cost_snapshot(
        priced_estimate,
        graph_,
        org_id=uuid4(),
        architecture_id=uuid4(),
        version_id=uuid4(),
        run_id=uuid4(),
        evidence_id=None,
    )

    assert estimate.total_cents == 1
    assert sum(item.monthly_cents for item in lines) == 1
    assert estimate.unallocated_cents == 0
    assert lines[0].monthly_cents == 1  # deterministic: first largest line wins
    assert lines[0].usage["category"] == "compute"
    assert lines[0].price_refs == [{"sku": "AmazonEC2/instance.t3.micro", "unitPrice": 0.05}]

"""Cost estimate snapshot: the in-house engine's output → immutable evidence rows.

Money leaves the engine as integer micro-dollars per line. Evidence stores integer cents, so each
line is floored and the rounding residual is added to the largest line: ``sum(lines) == total``
must always hold. A line whose service id is not in the version lands in ``unallocated_cents``
instead of disappearing.
"""

from uuid import UUID

from app.core.ids import IdPrefix, encode
from app.modules.evidence.domain.entities import CostEstimate, CostLine
from app.modules.evidence.domain.value_objects import CostAssumptions, CostBasis
from app.modules.evidence.ports.outbound import PricedEstimate, PricedLine, VersionGraph


def _cents(micros: int) -> int:
    return max(0, micros) // 10_000


def _total_cents(micros: int) -> int:
    return (max(0, micros) + 5_000) // 10_000


def _component(value: str) -> UUID | None:
    try:
        return UUID(value)
    except (TypeError, ValueError):
        return None


def _public(value: str) -> str:
    component = _component(value)
    return encode(IdPrefix.COMPONENT, component) if component is not None else value


def _line_usage(line: PricedLine) -> dict[str, object]:
    return {
        "quantity": float(line.quantity),
        "unit": line.unit,
        "category": line.category,
        "hidden": line.is_hidden,
        "hint": line.hint,
        "formula": line.formula,
        "rule": line.rule,
    }


def _price_refs(line: PricedLine) -> list[dict[str, object]]:
    refs: list[dict[str, object]] = []
    if line.sku:
        refs.append({"sku": line.sku, "unitPrice": float(line.unit_price)})
    return refs


def build_cost_snapshot(
    priced: PricedEstimate,
    graph: VersionGraph,
    *,
    org_id: UUID,
    architecture_id: UUID,
    version_id: UUID,
    run_id: UUID,
    evidence_id: UUID | None,
) -> tuple[CostEstimate, list[CostLine]]:
    known = {component.id for component in graph.components}
    amounts: list[tuple[PricedLine, UUID | None, int]] = []
    for line in priced.lines:
        component_id = _component(line.service_id)
        mapped = component_id if component_id in known else None
        amounts.append((line, mapped, _cents(line.monthly_micros)))

    total_micros = sum(line.monthly_micros for line in priced.lines)
    total_cents = _total_cents(total_micros)
    allocated = sum(cents for _, mapped, cents in amounts if mapped is not None)
    unallocated = sum(cents for _, mapped, cents in amounts if mapped is None)
    residual = total_cents - allocated - unallocated
    if residual and amounts:
        # Add the rounding remainder to the largest line so the lines add up to the total.
        index = max(range(len(amounts)), key=lambda position: amounts[position][0].monthly_micros)
        line, mapped, cents = amounts[index]
        amounts[index] = (line, mapped, cents + residual)
        if mapped is None:
            unallocated += residual
        else:
            allocated += residual

    hidden_cents = sum(cents for line, _mapped, cents in amounts if line.is_hidden)
    estimate = CostEstimate(
        org_id=org_id,
        architecture_id=architecture_id,
        version_id=version_id,
        run_id=run_id,
        evidence_id=evidence_id,
        total_cents=total_cents,
        currency=priced.currency,
        basis=CostBasis.ESTIMATE,
        assumptions=CostAssumptions(
            region=priced.region,
            profile=priced.profile,
            notes=list(priced.assumptions),
            price_book_version=priced.price_book_version,
            hidden_cents=hidden_cents,
            unpriced=[
                {
                    "componentId": _public(item.service_id),
                    "typeKey": item.type_key,
                    "reason": item.reason,
                }
                for item in priced.unpriced
            ],
            hints=list(priced.hints),
        ),
        unallocated_cents=unallocated,
        price_date=priced.price_date,
    )
    lines = [
        CostLine(
            org_id=org_id,
            estimate_id=estimate.id,
            component_id=mapped,
            label=line.label,
            monthly_cents=cents,
            usage=_line_usage(line),
            price_refs=_price_refs(line),
        )
        for line, mapped, cents in amounts
    ]
    return estimate, lines


__all__ = ["build_cost_snapshot"]

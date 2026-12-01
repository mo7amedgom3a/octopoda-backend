"""The estimate pipeline: validate → price each service → run hidden-cost rules → total.

Pure and synchronous: every price is already in the ``PriceBook``, so one estimate does no I/O.
"""

from app.modules.cost.application.errors import CostInputError
from app.modules.cost.application.graph_context import GraphContext
from app.modules.cost.application.handlers import FREE, REGISTRY
from app.modules.cost.application.hidden import HIDDEN_RULES
from app.modules.cost.application.scope import PricingScope
from app.modules.cost.domain.estimate import CostEstimate, build_estimate
from app.modules.cost.domain.inputs import CostInput
from app.modules.cost.domain.repositories import PriceBook

MAX_SERVICES = 2_000


def validate_input(data: CostInput) -> None:
    if not data.services:
        raise CostInputError("At least one service is required", paths=["services"])
    if len(data.services) > MAX_SERVICES:
        raise CostInputError(f"At most {MAX_SERVICES} services per estimate", paths=["services"])
    ids = [s.id for s in data.services]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise CostInputError("Service ids must be unique", details={"duplicates": duplicates})
    known = set(ids)
    unknown_parents = sorted({s.parent_id for s in data.services if s.parent_id and s.parent_id not in known})
    if unknown_parents:
        raise CostInputError("parentId references an unknown service", details={"ids": unknown_parents})
    dangling = sorted({e for c in data.connections for e in (c.from_id, c.to_id) if e not in known})
    if dangling:
        raise CostInputError("A connection references an unknown service", details={"ids": dangling})


def run_estimate(data: CostInput, book: PriceBook) -> CostEstimate:
    validate_input(data)
    scope = PricingScope(book=book, graph=GraphContext(data))
    for service in data.services:
        if service.type_key in FREE:
            continue
        handler = REGISTRY.get(service.type_key)
        if handler is None:
            scope.gap(service, f"No cost model for {service.type_key} yet")
            continue
        handler(service, scope)
    for rule in HIDDEN_RULES:
        rule(scope)
    return build_estimate(
        lines=scope.lines,
        unpriced=scope.unpriced,
        assumptions=scope.assumptions,
        currency="USD",
        region=data.default_region,
        profile=data.profile.value,
        price_book_version=book.version,
        price_date=book.price_date,
    )

"""Builders shared by the cost unit tests: the real rate cards as an in-memory price book."""

from decimal import Decimal
from functools import cache
from typing import Any

from app.modules.cost.application.engine import run_estimate
from app.modules.cost.application.price_book import MemoryPriceBook
from app.modules.cost.application.rate_cards import load_rate_cards
from app.modules.cost.domain.estimate import CostEstimate, CostLine
from app.modules.cost.domain.inputs import ConnectionSpec, CostInput, ServiceSpec
from app.modules.cost.domain.value_objects import UsageProfileName
from app.shared.vocabulary import Intent

REGION = "us-east-1"


@cache
def book() -> MemoryPriceBook:
    return MemoryPriceBook(sku for card in load_rate_cards() for sku in card.skus)


def svc(id_: str, type_key: str, **kwargs: Any) -> ServiceSpec:
    return ServiceSpec(id=id_, type_key=type_key, name=kwargs.pop("name", id_), **kwargs)


def edge(
    from_id: str, to_id: str, intent: Intent = Intent.ROUTES_TO, gb: int | str | None = None
) -> ConnectionSpec:
    return ConnectionSpec(
        from_id=from_id, to_id=to_id, intent=intent, gb_per_month=Decimal(str(gb)) if gb is not None else None
    )


def estimate(
    *services: ServiceSpec,
    connections: tuple[ConnectionSpec, ...] = (),
    profile: UsageProfileName = UsageProfileName.GROWTH,
    **overrides: Any,
) -> CostEstimate:
    data = CostInput(
        services=services,
        connections=connections,
        default_region=REGION,
        profile=profile,
        usage_overrides=overrides,
    )
    return run_estimate(data, book())


def usd(micros: int) -> Decimal:
    return (Decimal(micros) / 1_000_000).quantize(Decimal("0.01"))


def lines(result: CostEstimate, *, rule: str | None = None, service: str | None = None) -> list[CostLine]:
    return [
        line
        for line in result.lines
        if (rule is None or line.rule == rule) and (service is None or line.service_id == service)
    ]


def private_network() -> tuple[ServiceSpec, ...]:
    """vpc > public-a (NAT) / private-a / private-b, in two AZs."""
    return (
        svc("vpc", "aws_vpc"),
        svc(
            "pub-a",
            "aws_subnet",
            parent_id="vpc",
            config={"tier": "public", "availability_zone": "us-east-1a"},
        ),
        svc(
            "priv-a",
            "aws_subnet",
            parent_id="vpc",
            config={"tier": "private", "availability_zone": "us-east-1a"},
        ),
        svc(
            "priv-b",
            "aws_subnet",
            parent_id="vpc",
            config={"tier": "private", "availability_zone": "us-east-1b"},
        ),
        svc("nat", "aws_nat_gateway", parent_id="pub-a"),
    )

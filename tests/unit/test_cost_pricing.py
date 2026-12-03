"""Cost module building blocks: tier arithmetic, rate cards, usage resolution, graph placement."""

from decimal import Decimal

import pytest

from app.modules.cost.application.bedrock_models import MODELS
from app.modules.cost.application.errors import RateCardError
from app.modules.cost.application.graph_context import GraphContext
from app.modules.cost.application.rate_cards import load_rate_cards, parse_rate_card
from app.modules.cost.application.usage import PROFILES, resolve_usage
from app.modules.cost.domain.entities import PriceTier
from app.modules.cost.domain.inputs import CostInput
from app.modules.cost.domain.pricing import first_rate, tiered_cost
from app.modules.cost.domain.value_objects import UsageProfileName, to_micros
from tests.unit.cost_factories import book, private_network, svc

# --- tiers -------------------------------------------------------------------------------------

S3_TIERS = [
    PriceTier(start=Decimal(0), end=Decimal(51200), rate=Decimal("0.023")),
    PriceTier(start=Decimal(51200), end=Decimal(512000), rate=Decimal("0.022")),
    PriceTier(start=Decimal(512000), rate=Decimal("0.021")),
]


def test_flat_rate() -> None:
    assert tiered_cost(Decimal(730), [PriceTier(rate=Decimal("0.045"))]) == Decimal("32.850")


def test_graduated_tiers_bill_each_unit_at_its_own_rate() -> None:
    cost = tiered_cost(Decimal(61200), S3_TIERS)
    assert cost == Decimal(51200) * Decimal("0.023") + Decimal(10000) * Decimal("0.022")


def test_free_allowance_is_a_zero_tier() -> None:
    egress = [
        PriceTier(start=Decimal(0), end=Decimal(100), rate=Decimal(0)),
        PriceTier(start=Decimal(100), rate=Decimal("0.09")),
    ]
    assert tiered_cost(Decimal(80), egress) == 0
    assert tiered_cost(Decimal(500), egress) == Decimal(400) * Decimal("0.09")


@pytest.mark.parametrize("quantity", [Decimal(0), Decimal(-5)])
def test_non_positive_quantity_costs_nothing(quantity: Decimal) -> None:
    assert tiered_cost(quantity, S3_TIERS) == 0


def test_micros_round_half_up() -> None:
    assert to_micros(Decimal("0.0000005")) == 1
    assert to_micros(Decimal("32.85")) == 32_850_000


# --- rate cards --------------------------------------------------------------------------------

REQUIRED_SKUS = [
    ("AmazonEC2", "instance.t3.micro"),
    ("AmazonEC2", "ebs.gp3.storage"),
    ("AmazonEC2", "ebs.gp3.iops"),
    ("AmazonEC2", "ebs.gp3.throughput"),
    ("AmazonRDS", "instance.postgres.db.t3.micro"),
    ("AmazonRDS", "instance.mysql.db.t3.micro"),
    ("AmazonRDS", "storage.gp2"),
    ("AmazonRDS", "backup.storage"),
    ("AWSLambda", "requests"),
    ("AWSLambda", "compute.x86_64"),
    ("AWSLambda", "compute.arm64"),
    ("AmazonS3", "storage.standard"),
    ("AmazonS3", "requests.tier1"),
    ("AmazonS3", "requests.tier2"),
    ("AWSELB", "alb.hours"),
    ("AWSELB", "alb.lcu"),
    ("AWSELB", "nlb.hours"),
    ("AWSELB", "nlb.lcu"),
    ("AmazonVPC", "nat.hours"),
    ("AmazonVPC", "nat.bytes"),
    ("AmazonVPC", "public_ipv4.hours"),
    ("AmazonVPC", "endpoint.interface.hours"),
    ("AWSQueueService", "requests.standard"),
    ("AWSQueueService", "requests.fifo"),
    ("AWSDataTransfer", "internet.out"),
    ("AWSDataTransfer", "inter_az"),
    ("AmazonCloudWatch", "logs.ingestion"),
    ("AmazonCloudWatch", "logs.storage"),
    *[
        ("AmazonBedrock", f"{model.id}.{kind}")
        for model in MODELS.values()
        for kind in ("input", "output")
    ],
]


def test_model_samples_match_the_rate_card() -> None:
    for model in MODELS.values():
        for kind, expected in (("input", model.input_per_token), ("output", model.output_per_token)):
            sku = book().get("AmazonBedrock", "us-east-1", f"{model.id}.{kind}")
            assert sku is not None, f"missing {model.id}.{kind}"
            assert first_rate(sku.tiers) == Decimal(str(expected))


def test_every_card_parses_and_covers_its_regions() -> None:
    cards = load_rate_cards()
    assert cards
    for card in cards:
        assert card.source.sku_count == len(card.skus) > 0
        assert len(card.source.checksum) == 64


@pytest.mark.parametrize("region", sorted(book().regions()))
@pytest.mark.parametrize(("service_code", "sku_code"), REQUIRED_SKUS)
def test_every_sku_a_handler_needs_exists_in_every_region(
    region: str, service_code: str, sku_code: str
) -> None:
    assert book().get(service_code, region, sku_code) is not None


CARD = b"""
provider: aws
serviceCode: AWSTest
effectiveDate: 2025-01-01
regions: [us-east-1, eu-west-1]
skus:
  - {code: a, unit: Hrs, rate: 1}
  - prefix: size.
    unit: Hrs
    rates: {small: 2, large: 4}
regionOverrides:
  eu-west-1: {a: {rate: 1.5}}
"""


def test_card_expands_tables_and_applies_region_overrides() -> None:
    card = parse_rate_card(CARD, "aws/test.yaml")
    by_key = {(s.region, s.sku_code): s for s in card.skus}
    assert len(card.skus) == 6
    assert by_key[("us-east-1", "a")].tiers[0].rate == 1
    assert by_key[("eu-west-1", "a")].tiers[0].rate == Decimal("1.5")
    assert by_key[("us-east-1", "size.large")].attributes == {"name": "large"}


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (CARD.replace(b"eu-west-1: {a:", b"ap-south-1: {a:"), "unlisted regions"),
        (CARD.replace(b"rates: {small: 2, large: 4}", b"rates: {}"), "rates"),
        (
            CARD.replace(b"  - {code: a, unit: Hrs, rate: 1}\n", b"  - {code: a, unit: Hrs, rate: 1}\n" * 2),
            "duplicate",
        ),
        (
            CARD.replace(
                b"{code: a, unit: Hrs, rate: 1}",
                b"{code: a, unit: Hrs, tiers: [{start: 0, end: 5, rate: 1}, {start: 6, rate: 2}]}",
            ),
            "contiguous",
        ),
        (b"provider: aws\n", "required"),
    ],
)
def test_invalid_cards_are_rejected(raw: bytes, message: str) -> None:
    with pytest.raises(RateCardError, match=message):
        parse_rate_card(raw, "aws/test.yaml")


# --- usage and placement -----------------------------------------------------------------------


def test_usage_resolution_order_is_profile_then_estimate_then_service() -> None:
    profile = PROFILES[UsageProfileName.SANDBOX]
    usage = resolve_usage(profile, {"requests_per_month": 50, "storage_gb": 9}, {"storage_gb": 1})
    assert usage.dec("requests_per_month") == 50
    assert usage.dec("storage_gb") == 1
    assert usage.dec("egress_gb") == profile.egress_gb
    assert usage.dec("missing", 7) == 7


def test_placement_comes_from_the_parent_chain() -> None:
    graph = GraphContext(
        CostInput(
            services=(*private_network(), svc("fn", "aws_lambda_function", parent_id="priv-b")),
            default_region="us-east-1",
        )
    )
    fn = graph.services["fn"]
    assert graph.subnet_tier(fn) == "private"
    assert graph.availability_zone(fn) == "us-east-1b"
    assert graph.vpc_of(fn) == "vpc"
    assert graph.subnet_tier(graph.services["nat"]) == "public"


def test_a_flat_list_can_state_placement_in_config() -> None:
    graph = GraphContext(
        CostInput(
            services=(
                svc("fn", "aws_instance", config={"subnet_tier": "private", "availability_zone": "x"}),
            ),
            default_region="us-east-1",
        )
    )
    fn = graph.services["fn"]
    assert graph.subnet_tier(fn) == "private"
    assert graph.availability_zone(fn) == "x"
    assert graph.vpc_of(fn) is None

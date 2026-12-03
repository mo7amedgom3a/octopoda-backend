"""Phase 2 pricing ingestion: AWS row mappers, tier assembly, the ingest service, the CSV client
and the Temporal schedule. Row values below are copied from the real us-east-1 price files."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.modules.cost.application.ingest.assembler import SkuAssembler
from app.modules.cost.application.ingest.aws_mappers import (
    AWS_OFFERS,
    agentcore_mapper,
    apigateway_mapper,
    data_transfer_mapper,
    dynamodb_mapper,
    ec2_mapper,
    ecr_mapper,
    ecs_mapper,
    elb_mapper,
    events_mapper,
    kms_mapper,
    lambda_mapper,
    rds_mapper,
    s3_mapper,
    secrets_mapper,
    sns_mapper,
    sqs_mapper,
    usage_type,
    vpc_mapper,
)
from app.modules.cost.application.ingest.service import PricingIngestService
from app.modules.cost.domain.value_objects import PriceSourceKind
from app.modules.cost.infrastructure.aws_pricing import AwsPriceListClient
from app.modules.cost.ports.outbound import OfferFile
from app.modules.cost.workflows.schedule import build_schedule, ingest_request
from app.shared.vocabulary import Provider


def row(**values: str) -> dict[str, str]:
    base = {
        "TermType": "OnDemand",
        "StartingRange": "0",
        "EndingRange": "Inf",
        "Unit": "Hrs",
        "PricePerUnit": "1",
    }
    return base | values


# --- mappers -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("USE1-NatGateway-Hours", "NatGateway-Hours"),
        ("USW2-BoxUsage:t3.micro", "BoxUsage:t3.micro"),
        ("EU-DataTransfer-Out-Bytes", "DataTransfer-Out-Bytes"),
        ("APN1-Request", "Request"),
        ("Global-Request", "Global-Request"),  # free-tier rows keep their name and are ignored
        ("TS-LoadBalancerUsage", "TS-LoadBalancerUsage"),  # not a region prefix
    ],
)
def test_usage_type_strips_only_region_prefixes(raw: str, expected: str) -> None:
    assert usage_type({"usageType": raw}) == expected


def test_lambda_requests_and_tiered_compute() -> None:
    requests = lambda_mapper(row(usageType="Request", Unit="Requests", PricePerUnit="0.0000002000"))
    tier2 = lambda_mapper(
        row(
            usageType="USW2-Lambda-GB-Second",
            StartingRange="6000000000",
            EndingRange="15000000000",
            PricePerUnit="0.000015",
        )
    )
    assert requests is not None
    assert (requests.sku_code, requests.rate) == ("requests", Decimal("0.0000002000"))
    assert tier2 is not None
    assert (tier2.sku_code, tier2.start, tier2.end) == (
        "compute.x86_64",
        Decimal(6000000000),
        Decimal(15000000000),
    )
    assert lambda_mapper(row(usageType="Global-Request", PricePerUnit="0")) is None
    assert lambda_mapper(row(usageType="Lambda-Provisioned-GB-Second")) is None


def test_new_service_mappers_use_the_same_codes_as_the_rate_cards() -> None:
    api = apigateway_mapper(
        row(
            usageType="USE1-ApiGatewayHttpRequest",
            Unit="Requests",
            StartingRange="0",
            EndingRange="300000000",
            PricePerUnit="0.0000010000",
        )
    )
    assert api is not None
    assert (api.service_code, api.sku_code, api.end) == (
        "AmazonApiGateway",
        "http.requests",
        Decimal(300000000),
    )
    sns = sns_mapper(
        row(
            usageType="USE1-Requests-Tier1",
            Unit="Requests",
            StartingRange="1000000",
            EndingRange="Inf",
            PricePerUnit="0.0000005",
            **{"Product Family": "API Request"},
        )
    )
    assert sns is not None and sns.sku_code == "publish.requests"
    ecr = ecr_mapper(
        row(
            usageType="TimedStorage-ByteHrs",
            Unit="GB-Mo",
            PricePerUnit="0.1",
            **{"Product Family": "EC2 Container Registry"},
        )
    )
    assert ecr is not None and ecr.sku_code == "storage.standard"
    vcpu = ecs_mapper(row(usageType="USE1-Fargate-vCPU-Hours:perCPU", Unit="hours", PricePerUnit="0.04048"))
    memory = ecs_mapper(row(usageType="USE1-Fargate-GB-Hours", Unit="hours", PricePerUnit="0.004445"))
    assert vcpu is not None and vcpu.sku_code == "vcpu.hours"
    assert memory is not None and memory.sku_code == "gb.hours"
    assert ecs_mapper(row(usageType="USE1-Fargate-ARM-vCPU-Hours:perCPU", PricePerUnit="0.03238")) is None
    events = events_mapper(
        row(
            usageType="USE1-Event-64K-Chunks",
            operation="PutEvents",
            Unit="64K-Chunks",
            PricePerUnit="0.000001",
        )
    )
    assert events is not None and events.sku_code == "events"
    keys = kms_mapper(row(usageType="us-east-1-KMS-Keys", Unit="Keys", PricePerUnit="1"))
    requests = kms_mapper(row(usageType="us-east-1-KMS-Requests", Unit="Requests", PricePerUnit="0.000003"))
    assert keys is not None and keys.sku_code == "key.month"
    assert requests is not None and requests.sku_code == "requests"
    secret = secrets_mapper(
        row(usageType="USE1-AWSSecretsManager-Secrets", Unit="Secrets", PricePerUnit="0.4")
    )
    assert secret is not None and secret.sku_code == "secret.month"
    read = dynamodb_mapper(
        row(usageType="ReadRequestUnits", Unit="ReadRequestUnits", PricePerUnit="0.000000125")
    )
    assert read is not None and read.sku_code == "read_units"
    assert dynamodb_mapper(row(usageType="IA-ReadRequestUnits", PricePerUnit="0.000000155")) is None
    runtime = agentcore_mapper(
        row(
            usageType="USE1-Runtime:Consumption-based:vCPU-v2-x86",
            Unit="vCPU-Hours",
            PricePerUnit="0.1505",
        )
    )
    assert runtime is not None
    assert (runtime.service_code, runtime.sku_code) == (
        "AmazonBedrockAgentCore",
        "runtime.vcpu.hours",
    )
    vectors = s3_mapper(row(usageType="Vectors-TimedStorage-ByteHrs", Unit="GB-Mo", PricePerUnit="0.06"))
    assert vectors is not None and vectors.sku_code == "vectors.storage"


def test_sqs_s3_elb_vpc_and_data_transfer() -> None:
    api = {"Product Family": "API Request"}
    fifo = sqs_mapper(
        row(usageType="Requests-FIFO-RBP", **api, **{"Queue Type": "FIFO (first-in, first-out)"})
    )
    standard_usw2 = sqs_mapper(row(usageType="USW2-Requests-Tier1", **api, **{"Queue Type": "Standard"}))
    assert fifo is not None
    assert fifo.sku_code == "requests.fifo"
    assert standard_usw2 is not None
    assert standard_usw2.sku_code == "requests.standard"
    assert sqs_mapper(row(usageType="Requests-Fair-RBP", **api, **{"Queue Type": "Fair"})) is None
    assert sqs_mapper(row(usageType="Global-Requests", **api, **{"Queue Type": "Any"})) is None
    assert s3_mapper(row(usageType="TimedStorage-ByteHrs", **{"Volume Type": "Intelligent-Tiering"})) is None
    assert s3_mapper(row(usageType="Tables-Requests-Tier1")) is None
    assert (
        s3_mapper(row(usageType="Requests-Tier1", **{"Product Family": "API Request"})).sku_code
        == "requests.tier1"
    )  # type: ignore[union-attr]
    alb = elb_mapper(row(usageType="LCUUsage", **{"Product Family": "Load Balancer-Application"}))
    assert alb is not None
    assert alb.sku_code == "alb.lcu"
    assert (
        elb_mapper(row(usageType="Outposts-LCUUsage", **{"Product Family": "Load Balancer-Application"}))
        is None
    )
    assert vpc_mapper(row(usageType="USE1-PublicIPv4:InUseAddress")).sku_code == "public_ipv4.hours"  # type: ignore[union-attr]
    assert vpc_mapper(row(usageType="USE1-PublicIPv4:IdleAddress")) is None
    egress = data_transfer_mapper(
        row(usageType="DataTransfer-Out-Bytes", **{"Transfer Type": "AWS Outbound"})
    )
    assert egress is not None
    assert egress.sku_code == "internet.out"
    assert (
        data_transfer_mapper(
            row(usageType="Global-DataTransfer-Out-Bytes", **{"Transfer Type": "AWS Outbound"})
        )
        is None
    )


def _rds(**values: str) -> dict[str, str]:
    return row(**{"Deployment Option": "Single-AZ", "License Model": "No license required", **values})


def test_rds_uses_the_full_instance_class_and_one_engine_for_storage() -> None:
    instance = rds_mapper(
        _rds(
            **{
                "Product Family": "Database Instance",
                "usageType": "InstanceUsage:db.m5.xl",
                "Instance Type": "db.m5.xlarge",
                "Database Engine": "PostgreSQL",
            }
        )
    )
    assert instance is not None
    assert instance.sku_code == "instance.postgres.db.m5.xlarge"
    multi_az = _rds(
        **{
            "Product Family": "Database Instance",
            "usageType": "Multi-AZUsage:db.t3.micro",
            "Database Engine": "MySQL",
        }
    )
    multi_az["Deployment Option"] = "Multi-AZ"
    assert rds_mapper(multi_az) is None
    aurora = _rds(
        **{
            "Product Family": "Database Instance",
            "usageType": "InstanceUsage:db.r5.large",
            "Database Engine": "Aurora PostgreSQL",
        }
    )
    assert rds_mapper(aurora) is None
    storage = rds_mapper(_rds(usageType="RDS:GP3-Storage", **{"Database Engine": "PostgreSQL"}))
    assert storage is not None
    assert storage.sku_code == "storage.gp3"
    assert (
        rds_mapper(_rds(usageType="RDS:GP3-Storage", **{"Database Engine": "MySQL"})) is None
    )  # same rate, listed once


def _ec2_instance(**overrides: str) -> dict[str, str]:
    return row(
        **{
            "Product Family": "Compute Instance",
            "usageType": "BoxUsage:t3.micro",
            "operation": "RunInstances",
            "Instance Type": "t3.micro",
            "Operating System": "Linux",
            "Tenancy": "Shared",
            "Pre Installed S/W": "NA",
            "License Model": "No License required",
            "CapacityStatus": "Used",
            **overrides,
        }
    )


def test_ec2_keeps_only_linux_shared_on_demand_and_routes_nat_to_vpc() -> None:
    linux = ec2_mapper(_ec2_instance())
    assert linux is not None
    assert (linux.service_code, linux.sku_code) == ("AmazonEC2", "instance.t3.micro")
    assert (
        ec2_mapper(_ec2_instance(**{"Operating System": "Windows", "operation": "RunInstances:0002"})) is None
    )
    assert ec2_mapper(_ec2_instance(**{"usageType": "HostBoxUsage:t3.micro", "Tenancy": "Host"})) is None
    assert ec2_mapper(_ec2_instance(**{"Pre Installed S/W": "SQL Web"})) is None
    assert ec2_mapper(_ec2_instance(CapacityStatus="AllocatedCapacityReservation")) is None
    nat = ec2_mapper(
        row(usageType="NatGateway-Bytes", operation="NatGateway", **{"Product Family": "NAT Gateway"})
    )
    assert nat is not None
    assert (nat.service_code, nat.sku_code) == ("AmazonVPC", "nat.bytes")
    assert (
        ec2_mapper(
            row(
                usageType="USE1-RegionalNatGateway-Bytes",
                operation="CloudWANDirectConnect",
                **{"Product Family": "NAT Gateway"},
            )
        )
        is None
    )
    gp3 = ec2_mapper(
        row(usageType="EBS:VolumeUsage.gp3", **{"Product Family": "Storage", "Volume API Name": "gp3"})
    )
    assert gp3 is not None
    assert gp3.sku_code == "ebs.gp3.storage"
    assert (
        ec2_mapper(
            row(usageType="EBS:VolumeUsage", **{"Product Family": "Storage", "Volume API Name": "standard"})
        )
        is None
    )


def test_every_offer_has_a_mapper() -> None:
    assert set(AWS_OFFERS) == {
        "AWSQueueService",
        "AWSELB",
        "AmazonVPC",
        "AmazonCloudWatch",
        "AmazonS3",
        "AWSLambda",
        "AWSDataTransfer",
        "AmazonRDS",
        "AmazonApiGateway",
        "AmazonSNS",
        "AmazonECR",
        "AmazonECS",
        "AWSEvents",
        "awskms",
        "AWSSecretsManager",
        "AmazonDynamoDB",
        "AmazonBedrockAgentCore",
        "AmazonEC2",
    }


# --- assembler ---------------------------------------------------------------------------------


def _tier(start: int, end: int | None, rate: str) -> dict[str, str]:
    return row(
        usageType="Request",
        StartingRange=str(start),
        EndingRange="Inf" if end is None else str(end),
        PricePerUnit=rate,
    )


def test_assembler_builds_tiers_and_drops_duplicates() -> None:
    assembler = SkuAssembler(Provider.AWS, "us-east-1", date(2026, 11, 25), "AWSLambda")
    for raw in (_tier(10, None, "0.5"), _tier(0, 10, "1"), _tier(0, 10, "1")):
        parsed = lambda_mapper(raw)
        assert parsed is not None
        assembler.add(parsed)
    (sku,) = assembler.build()
    assert [(t.start, t.end, t.rate) for t in sku.tiers] == [(0, 10, 1), (10, None, Decimal("0.5"))]
    assert sku.source == PriceSourceKind.AWS_BULK
    assert sku.attributes["offer"] == "AWSLambda"
    assert assembler.report.duplicates == 1


def test_assembler_rejects_overlapping_tiers() -> None:
    assembler = SkuAssembler(Provider.AWS, "us-east-1", date(2026, 11, 25), "AWSLambda")
    for raw in (_tier(0, None, "1"), _tier(0, None, "2")):
        parsed = lambda_mapper(raw)
        assert parsed is not None
        assembler.add(parsed)
    assert assembler.build() == []
    assert assembler.report.rejected == ["AWSLambda/requests"]


# --- service -----------------------------------------------------------------------------------


class FakeSource:
    def __init__(
        self, rows: list[dict[str, str]], *, offered: bool = True, version: str = "20261125205755"
    ) -> None:
        self._rows = rows
        self._offered = offered
        self._version = version
        self.streamed = 0

    async def locate(self, offer: str, region: str) -> OfferFile | None:
        if not self._offered:
            return None
        return OfferFile(offer=offer, region=region, version=self._version, url="https://x/index.csv")

    async def rows(self, file: OfferFile) -> AsyncIterator[dict[str, str]]:
        self.streamed += 1
        for item in self._rows:
            yield item


class FakeRepo:
    def __init__(self) -> None:
        self.skus: list[Any] = []
        self.sources: dict[str, str] = {}
        self.pruned_with: list[set[tuple[str, str]]] = []

    async def upsert(self, skus: Any) -> int:
        self.skus.extend(skus)
        return len(skus)

    async def record_source(self, source: Any) -> None:
        self.sources[source.name] = source.checksum

    async def source_checksum(self, provider: Provider, kind: PriceSourceKind, name: str) -> str | None:
        return self.sources.get(name)

    async def prune_offer(
        self, provider: Provider, region: str, offer: str, keep: set[tuple[str, str]]
    ) -> int:
        self.pruned_with.append(keep)
        return 2


def _service(source: FakeSource, repo: FakeRepo) -> PricingIngestService:
    @asynccontextmanager
    async def scope() -> AsyncIterator[Any]:
        yield repo

    return PricingIngestService(source, scope)


LAMBDA_ROWS = [
    row(usageType="Request", Unit="Requests", PricePerUnit="0.0000002"),
    row(usageType="Lambda-GB-Second-ARM", EndingRange="7500000000", PricePerUnit="0.0000133334"),
    row(usageType="Lambda-GB-Second-ARM", StartingRange="7500000000", PricePerUnit="0.0000120001"),
    row(usageType="Lambda-Edge-Request", PricePerUnit="0.0000006"),
]


async def test_ingest_maps_upserts_prunes_and_records_the_version() -> None:
    repo = FakeRepo()
    heartbeats: list[str] = []
    result = await _service(FakeSource(LAMBDA_ROWS), repo).ingest_offer(
        "AWSLambda", "us-east-1", heartbeat=heartbeats.append
    )
    assert result.status == "ingested"
    assert (result.skus, result.rows_matched, result.pruned) == (2, 3, 2)
    assert {s.sku_code for s in repo.skus} == {"requests", "compute.arm64"}
    assert repo.skus[0].effective_date == date(2026, 11, 25)
    assert repo.sources == {"AWSLambda/us-east-1": "20261125205755"}
    assert repo.pruned_with == [{("AWSLambda", "requests"), ("AWSLambda", "compute.arm64")}]
    assert result.missing == ("AWSLambda/compute.x86_64",)


async def test_unchanged_version_is_skipped_unless_forced() -> None:
    repo = FakeRepo()
    repo.sources["AWSLambda/us-east-1"] = "20261125205755"
    source = FakeSource(LAMBDA_ROWS)
    skipped = await _service(source, repo).ingest_offer("AWSLambda", "us-east-1")
    assert skipped.status == "unchanged"
    assert source.streamed == 0
    forced = await _service(source, repo).ingest_offer("AWSLambda", "us-east-1", force=True)
    assert forced.status == "ingested"


async def test_offer_not_sold_in_region_and_unknown_offer() -> None:
    result = await _service(FakeSource([], offered=False), FakeRepo()).ingest_offer(
        "AmazonRDS", "me-central-1"
    )
    assert result.status == "not_offered"
    with pytest.raises(ValueError, match="No mapper"):
        await _service(FakeSource([]), FakeRepo()).ingest_offer("AmazonRedshift", "us-east-1")


# --- CSV client --------------------------------------------------------------------------------

GLOBAL_INDEX = {
    "offers": {"AWSLambda": {"currentRegionIndexUrl": "/offers/v1.0/aws/AWSLambda/current/region_index.json"}}
}
REGION_INDEX = {
    "publicationDate": "2026-11-25T20:57:55Z",
    "regions": {
        "us-east-1": {
            "regionCode": "us-east-1",
            "currentVersionUrl": "/offers/v1.0/aws/AWSLambda/20261125205755/us-east-1/index.json",
        }
    },
}
CSV = (
    '"FormatVersion","v1.0"\n"Disclaimer","x"\n"Publication Date","2026-11-25T20:57:55Z"\n'
    '"Version","20261125205755"\n"OfferCode","AWSLambda"\n'
    '"SKU","TermType","usageType","Unit","StartingRange","EndingRange","PricePerUnit","PriceDescription"\n'
    '"A","OnDemand","Request","Requests","0","Inf","0.0000002000","Total requests, all regions"\n'
    '"B","Reserved","Request","Requests","0","Inf","0.0000001000","reserved"\n'
)


REQUESTED_PATHS: list[str] = []


def _transport(request: httpx.Request) -> httpx.Response:
    REQUESTED_PATHS.append(request.url.path)
    if request.url.path == "/offers/v1.0/aws/index.json":
        return httpx.Response(200, json=GLOBAL_INDEX)
    if request.url.path.endswith("region_index.json"):
        return httpx.Response(200, json=REGION_INDEX)
    if request.url.path == "/offers/v1.0/aws/AWSLambda/20261125205755/us-east-1/index.csv":
        return httpx.Response(200, text=CSV)
    return httpx.Response(404)


async def test_client_locates_the_csv_and_streams_only_on_demand_rows() -> None:
    REQUESTED_PATHS.clear()
    http = httpx.AsyncClient(transport=httpx.MockTransport(_transport))
    async with AwsPriceListClient("https://pricing.example", client=http) as client:
        file = await client.locate("AWSLambda", "us-east-1")
        assert file is not None
        assert file.version == "20261125205755"
        assert file.url.endswith("/20261125205755/us-east-1/index.csv")
        assert await client.locate("AWSLambda", "mars-1") is None
        assert await client.locate("AmazonRedshift", "us-east-1") is None
        rows = [r async for r in client.rows(file)]
    await http.aclose()
    assert "/offers/v1.0/aws/index.json" in REQUESTED_PATHS
    assert len(rows) == 1
    assert rows[0]["PriceDescription"] == "Total requests, all regions"  # quoted comma kept


# --- schedule ----------------------------------------------------------------------------------


def test_schedule_runs_every_offer_for_the_configured_regions() -> None:
    settings = Settings(
        environment="test", cost_pricing_regions=["us-east-1"], cost_pricing_schedule_cron="0 4 * * 2"
    )
    assert ingest_request(settings) == {"regions": ["us-east-1"], "offers": list(AWS_OFFERS), "force": False}
    schedule = build_schedule(settings)
    assert schedule.spec.cron_expressions == ["0 4 * * 2"]
    assert schedule.action.task_queue == settings.temporal_task_queue  # type: ignore[attr-defined]

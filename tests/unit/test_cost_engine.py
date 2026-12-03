"""Cost engine: per-service handlers, hidden-cost rules, validation and the service layer."""

from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

from app.core.errors import NotFoundError
from app.modules.cost.application.errors import (
    CostInputError,
    PricesNotLoadedError,
    UnsupportedRegionError,
)
from app.modules.cost.application.price_book import MemoryPriceBook
from app.modules.cost.application.services import CostService, graph_to_input
from app.modules.cost.domain.inputs import CostInput
from app.modules.cost.domain.value_objects import UsageProfileName
from app.modules.cost.ports.outbound import ArchitectureGraphDTO, GraphEdgeDTO, GraphNodeDTO
from app.shared.authz import ActorContext, Role
from app.shared.vocabulary import ActorRef, ActorType, Intent, Provider
from tests.unit.cost_factories import book, edge, estimate, lines, private_network, svc, usd

# --- handlers ----------------------------------------------------------------------------------


def test_ec2_instance_hours_times_count_plus_root_volume() -> None:
    result = estimate(svc("web", "aws_instance", config={"instance_type": "t3.medium", "count": 3}))
    compute, root = lines(result, service="web")
    assert usd(compute.monthly_micros) == Decimal("91.10")  # 730 x 0.0416 x 3
    assert usd(root.monthly_micros) == Decimal("1.92")  # 8 GB gp3 x 0.08 x 3


def test_unknown_instance_type_is_unpriced_not_zero() -> None:
    result = estimate(svc("web", "aws_instance", config={"instance_type": "x9.huge"}))
    assert any("instance.x9.huge" in u.reason for u in result.unpriced)


def test_gp3_only_bills_iops_and_throughput_above_the_baseline() -> None:
    result = estimate(svc("vol", "aws_ebs_volume", config={"size": 500, "iops": 6000, "throughput": 250}))
    by_label = {line.label: line for line in result.lines}
    assert usd(by_label["EBS gp3 storage"].monthly_micros) == Decimal("40.00")
    assert usd(by_label["EBS gp3 provisioned IOPS above 3,000"].monthly_micros) == Decimal("15.00")
    assert usd(by_label["EBS gp3 throughput above 125 MiB/s"].monthly_micros) == Decimal("5.00")
    assert all(line.is_hidden for line in lines(result, rule="ebs_gp3_overage"))


def test_lambda_free_tier_makes_a_sandbox_function_free() -> None:
    result = estimate(svc("fn", "aws_lambda_function"), profile=UsageProfileName.SANDBOX)
    own = [line for line in lines(result, service="fn") if line.rule is None]
    assert own
    assert sum(line.monthly_micros for line in own) == 0  # log ingestion is a separate hidden line


def test_lambda_without_free_tier_and_arm64() -> None:
    fn = svc(
        "fn",
        "aws_lambda_function",
        config={"memory_size": 1024, "architectures": ["arm64"]},
        usage={"requests_per_month": 10_000_000, "avg_duration_ms": 100, "free_tier": False},
    )
    requests, compute = lines(estimate(fn), service="fn")[:2]
    assert usd(requests.monthly_micros) == Decimal("2.00")
    assert usd(compute.monthly_micros) == Decimal("13.33")  # 1,000,000 GB-s x 0.0000133334
    assert compute.hint is None


def test_rds_engine_outside_the_model_is_unpriced() -> None:
    result = estimate(svc("db", "aws_db_instance", config={"engine": "aurora-postgresql"}))
    assert result.unpriced[0].service_id == "db"
    assert not lines(result, service="db")


def test_rds_multi_az_doubles_instance_and_storage_as_hidden_lines() -> None:
    db = svc(
        "db",
        "aws_db_instance",
        config={
            "engine": "mysql",
            "instance_class": "db.m5.large",
            "allocated_storage": 200,
            "multi_az": True,
            "backup_retention_period": 1,
        },
    )
    result = estimate(db)
    standby = lines(result, rule="rds_multi_az")
    assert [usd(line.monthly_micros) for line in standby] == [Decimal("124.83"), Decimal("23.00")]
    assert not lines(result, rule="rds_backup_storage")  # 1 day of retention is free


def test_s3_storage_and_request_split() -> None:
    result = estimate(
        svc("b", "aws_s3_bucket"), storage_gb=1000, requests_per_month=1_000_000, write_ratio=0.5
    )
    storage, puts, gets = lines(result, service="b")
    assert usd(storage.monthly_micros) == Decimal("23.00")
    assert usd(puts.monthly_micros) == Decimal("2.50")
    assert usd(gets.monthly_micros) == Decimal("0.20")


def test_nlb_and_fifo_queue_use_their_own_skus() -> None:
    result = estimate(
        svc("lb", "aws_lb", config={"load_balancer_type": "network"}),
        svc("q", "aws_sqs_queue", config={"fifo_queue": True}),
    )
    skus = {line.sku_code for line in result.lines}
    assert {"AWSELB/nlb.hours", "AWSELB/nlb.lcu", "AWSQueueService/requests.fifo"} <= skus


def test_free_and_unknown_types() -> None:
    result = estimate(svc("role", "aws_iam_role"), svc("t", "aws_unknown_service"))
    assert not lines(result, service="role")
    assert [u.service_id for u in result.unpriced] == ["t"]


# --- hidden costs ------------------------------------------------------------------------------


def test_nat_processing_for_private_traffic_to_s3_with_endpoint_hint() -> None:
    result = estimate(
        *private_network(),
        svc("fn", "aws_lambda_function", parent_id="priv-a"),
        svc("bucket", "aws_s3_bucket"),
        connections=(edge("fn", "bucket", Intent.WRITES_TO, gb=1000),),
    )
    (processing,) = lines(result, rule="nat_processing")
    assert processing.service_id == "nat"
    assert usd(processing.monthly_micros) == Decimal("45.00")
    assert processing.hint is not None
    assert "gateway VPC endpoint" in processing.hint


def test_s3_gateway_endpoint_removes_nat_processing() -> None:
    result = estimate(
        *private_network(),
        svc("fn", "aws_lambda_function", parent_id="priv-a"),
        svc("bucket", "aws_s3_bucket"),
        svc(
            "vpce",
            "aws_vpc_endpoint",
            parent_id="vpc",
            config={"service_name": "com.amazonaws.us-east-1.s3", "vpc_endpoint_type": "Gateway"},
        ),
        connections=(edge("fn", "bucket", Intent.WRITES_TO, gb=1000),),
    )
    assert not lines(result, rule="nat_processing")
    assert not lines(result, service="vpce")  # gateway endpoints are free


def test_nat_without_private_consumers_is_flagged_idle() -> None:
    (note,) = lines(estimate(*private_network()), rule="nat_idle")
    assert note.monthly_micros == 0
    assert note.hint


def test_cross_az_is_billed_on_both_sides_and_same_az_is_free() -> None:
    services = (
        *private_network(),
        svc("app", "aws_instance", parent_id="priv-a"),
        svc("db", "aws_db_instance", parent_id="priv-b"),
        svc("cache", "aws_instance", parent_id="priv-a"),
    )
    result = estimate(
        *services,
        connections=(edge("app", "db", Intent.READS_WRITES, gb=100), edge("app", "cache", gb=100)),
    )
    (cross,) = lines(result, rule="cross_az")
    assert usd(cross.monthly_micros) == Decimal("2.00")


def test_unknown_zones_record_an_assumption() -> None:
    result = estimate(svc("a", "aws_instance"), svc("b", "aws_instance"), connections=(edge("a", "b"),))
    assert not lines(result, rule="cross_az")
    assert any("cross-AZ transfer is not estimated" in a for a in result.assumptions)


def test_egress_is_pooled_across_services_with_one_free_allowance() -> None:
    result = estimate(
        svc("a", "aws_instance"),
        svc("b", "aws_instance"),
        svc("users", "external"),
        connections=(edge("a", "users", gb=300), edge("b", "users", gb=100)),
    )
    egress = lines(result, rule="internet_egress")
    assert sum(line.monthly_micros for line in egress) == 27_000_000  # (400 - 100 free) x 0.09
    assert [usd(line.monthly_micros) for line in egress] == [Decimal("20.25"), Decimal("6.75")]


def test_profile_egress_goes_to_the_public_load_balancer() -> None:
    (line,) = lines(estimate(svc("alb", "aws_lb")), rule="internet_egress")
    assert line.service_id == "alb"
    assert usd(line.monthly_micros) == Decimal("36.00")


def test_public_ipv4_for_nat_and_internet_facing_lb_but_not_internal() -> None:
    result = estimate(
        svc("nat", "aws_nat_gateway"),
        svc("pub", "aws_lb", config={"subnets": ["a", "b", "c"]}),
        svc("int", "aws_lb", config={"internal": True}),
    )
    counts = {line.service_id: line.quantity for line in lines(result, rule="public_ipv4")}
    assert counts == {"nat": Decimal(730), "pub": Decimal(2190)}


def test_lambda_logs_are_priced_on_its_log_group_and_retention_caps_storage() -> None:
    result = estimate(
        svc("fn", "aws_lambda_function"),
        svc("lg", "aws_cloudwatch_log_group", owner_id="fn", config={"retention_in_days": 30}),
        requests_per_month=100_000_000,
        log_kb_per_request=2,
    )
    ingestion, storage = lines(result, rule="log_ingestion")
    assert ingestion.service_id == storage.service_id == "lg"
    assert usd(ingestion.monthly_micros) == Decimal("95.37")  # 190.73 GB x $0.50
    assert storage.hint is None
    assert storage.quantity == ingestion.quantity  # 30 days retained = one month


def test_golden_architecture() -> None:
    result = estimate(
        *private_network(),
        svc("alb", "aws_lb", parent_id="pub-a"),
        svc("fn", "aws_lambda_function", parent_id="priv-a", config={"memory_size": 512}),
        svc("logs", "aws_cloudwatch_log_group", owner_id="fn"),
        svc(
            "db",
            "aws_db_instance",
            parent_id="priv-b",
            config={"instance_class": "db.t4g.medium", "allocated_storage": 100, "multi_az": True},
        ),
        svc("bucket", "aws_s3_bucket"),
        svc("q", "aws_sqs_queue"),
        connections=(
            edge("alb", "fn", Intent.INVOKES),
            edge("fn", "bucket", Intent.WRITES_TO, gb=200),
            edge("fn", "db", Intent.READS_WRITES, gb=30),
            edge("fn", "q", Intent.PUBLISHES_TO),
        ),
    )
    assert usd(result.total_micros) == Decimal("250.34")
    assert usd(result.hidden_total_micros) == Decimal("124.70")
    assert {line.rule for line in result.lines if line.is_hidden} == {
        "nat_processing",
        "cross_az",
        "internet_egress",
        "public_ipv4",
        "rds_multi_az",
        "rds_backup_storage",
        "log_ingestion",
    }
    assert not result.unpriced
    assert sum(result.totals_by_category.values()) == result.total_micros


# --- validation --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("services", "connections"),
    [
        ((svc("a", "aws_vpc"), svc("a", "aws_vpc")), ()),
        ((svc("a", "aws_subnet", parent_id="nope"),), ()),
        ((svc("a", "aws_vpc"),), (edge("a", "ghost"),)),
    ],
)
def test_invalid_input_is_rejected(services: tuple[Any, ...], connections: tuple[Any, ...]) -> None:
    with pytest.raises(CostInputError):
        estimate(*services, connections=connections)


# --- service layer -----------------------------------------------------------------------------


class FakeSkus:
    def __init__(self, loaded: MemoryPriceBook) -> None:
        self._book = loaded

    async def load_book(self, provider: Provider, regions: Any) -> MemoryPriceBook:
        wanted = set(regions)
        return MemoryPriceBook(
            s for s in book()._skus.values() if s.region in wanted and s.region in self._book.regions()
        )

    async def known_regions(self, provider: Provider) -> frozenset[str]:
        return self._book.regions()

    async def upsert(self, skus: Any) -> int:
        return len(skus)

    async def record_source(self, source: Any) -> None:
        return None


class FakeGraphs:
    def __init__(self, graph: ArchitectureGraphDTO | None) -> None:
        self._graph = graph

    async def load(self, org_id: UUID, architecture_id: UUID) -> ArchitectureGraphDTO | None:
        return self._graph


def _input(region: str = "us-east-1", provider: Provider = Provider.AWS) -> CostInput:
    return CostInput(services=(svc("b", "aws_s3_bucket"),), default_region=region, provider=provider)


def _viewer() -> ActorContext:
    return ActorContext(
        actor=ActorRef(type=ActorType.USER, id="usr_x"),
        org_id=UUID(int=1),
        org_slug="acme",
        role=Role.VIEWER,
        scopes=frozenset(),
    )


async def test_service_estimates_with_loaded_prices() -> None:
    result = await CostService(FakeSkus(book())).estimate(_input())
    assert result.total_micros > 0


async def test_service_rejects_regions_without_prices() -> None:
    with pytest.raises(UnsupportedRegionError) as exc:
        await CostService(FakeSkus(book())).estimate(_input("mars-north-1"))
    assert "us-east-1" in exc.value.details["supported"]


async def test_service_reports_missing_prices_and_providers() -> None:
    with pytest.raises(PricesNotLoadedError):
        await CostService(FakeSkus(MemoryPriceBook([]))).estimate(_input())
    with pytest.raises(CostInputError):
        await CostService(FakeSkus(book())).estimate(_input(provider=Provider.GCP))


def _graph() -> ArchitectureGraphDTO:
    return ArchitectureGraphDTO(
        revision=3,
        nodes=(
            GraphNodeDTO(
                id="cmp_fn",
                handle="api",
                name="api",
                kind="aws_lambda_function",
                parent_id=None,
                owner_id=None,
            ),
            GraphNodeDTO(
                id="cmp_b", handle="files", name="files", kind="aws_s3_bucket", parent_id=None, owner_id=None
            ),
            GraphNodeDTO(
                id="cmp_old",
                handle="old",
                name="old",
                kind="aws_s3_bucket",
                parent_id=None,
                owner_id=None,
                lifecycle="deleted",
            ),
        ),
        edges=(
            GraphEdgeDTO(
                id="edg_1", from_id="cmp_fn", to_id="cmp_b", intent="writes_to", config={"gbPerMonth": 12}
            ),
            GraphEdgeDTO(id="edg_2", from_id="cmp_fn", to_id="cmp_old", intent="writes_to"),
        ),
    )


def test_graph_mapping_skips_deleted_components_and_reads_edge_volume() -> None:
    data = graph_to_input(
        _graph(),
        provider=Provider.AWS,
        region="us-east-1",
        profile=UsageProfileName.SANDBOX,
        usage_overrides={},
        service_usage={"files": {"storage_gb": 42}},
    )
    assert [s.id for s in data.services] == ["cmp_fn", "cmp_b"]
    assert data.services[1].usage == {"storage_gb": 42}
    (conn,) = data.connections
    assert conn.gb_per_month == 12
    assert conn.intent == Intent.WRITES_TO


async def test_architecture_estimate_and_missing_graph() -> None:
    kwargs: dict[str, Any] = {
        "org_id": UUID(int=1),
        "project_id": UUID(int=2),
        "architecture_id": UUID(int=3),
        "provider": Provider.AWS,
        "region": "us-east-1",
    }
    found = await CostService(FakeSkus(book()), FakeGraphs(_graph())).estimate_architecture(
        _viewer(), **kwargs
    )
    assert {line.service_id for line in found.lines} >= {"cmp_fn", "cmp_b"}
    with pytest.raises(NotFoundError):
        await CostService(FakeSkus(book()), FakeGraphs(None)).estimate_architecture(_viewer(), **kwargs)


def test_fargate_task_definition_is_priced_not_shadowed_by_the_free_list() -> None:
    task = svc("task", "aws_ecs_task_definition", config={"cpu": "512", "memory": "1024"})
    result = estimate(task)
    vcpu, memory = lines(result, service="task")
    assert usd(vcpu.monthly_micros) == Decimal("14.78")  # 730 x 0.5 vCPU x 0.04048
    assert usd(memory.monthly_micros) == Decimal("3.24")  # 730 x 1 GB x 0.004445
    assert result.unpriced == ()


def test_agentcore_runtime_prices_vcpu_and_memory() -> None:
    runtime = svc("runtime", "aws_bedrockagentcore_agent_runtime")
    result = estimate(runtime)
    vcpu, memory = lines(result, service="runtime")
    assert usd(vcpu.monthly_micros) == Decimal("219.73")  # 2 x 730 x 0.1505
    assert usd(memory.monthly_micros) == Decimal("58.11")  # 4 x 730 x 0.0199


def test_agentcore_gateway_and_memory() -> None:
    result = estimate(
        svc("gateway", "aws_bedrockagentcore_gateway"),
        svc("memory", "aws_bedrockagentcore_memory"),
    )
    gateway = lines(result, service="gateway")[0]
    memory = lines(result, service="memory")[0]
    assert usd(gateway.monthly_micros) == Decimal("25.00")  # 5M invocations x 0.000005
    assert usd(memory.monthly_micros) == Decimal("10.00")  # 100 GB x 0.10


def test_s3_vectors_storage_and_query_requests() -> None:
    result = estimate(
        svc("vectors", "aws_s3vectors_vector_bucket", parent_id=None),
        svc("index", "aws_s3vectors_index"),
    )
    storage = lines(result, service="vectors")[0]
    queries = lines(result, service="index")[0]
    assert usd(storage.monthly_micros) == Decimal("6.00")  # 100 GB x 0.06
    assert usd(queries.monthly_micros) == Decimal("27.50")  # 500k queries x 0.000055


def test_dynamodb_on_demand_units_and_storage_free_tier() -> None:
    table = svc(
        "table",
        "aws_dynamodb_table",
        usage={"requests_per_month": 10_000_000, "storage_gb": 100},
    )
    result = estimate(table)
    reads, writes, storage = lines(result, service="table")
    assert usd(reads.monthly_micros) == Decimal("0.88")  # 7M reads x 0.000000125
    assert usd(writes.monthly_micros) == Decimal("1.88")  # 3M writes x 0.000000625
    assert usd(storage.monthly_micros) == Decimal("18.75")  # (100 - 25) GB x 0.25


def test_bedrock_model_inference_is_excluded_by_default() -> None:
    agent = svc("agent", "aws_bedrockagent_agent", usage={"requests_per_month": 5_000_000})
    result = estimate(agent)
    assert lines(result, service="agent") == []
    assert any("model inference is excluded" in note for note in result.assumptions)


def test_bedrock_model_calls_use_the_selected_model() -> None:
    agent = svc(
        "agent",
        "aws_bedrockagent_agent",
        config={"foundation_model": "deepseek.r1-v1:0"},
        usage={
            "requests_per_month": 5_000_000,
            "model_calls_per_month": 100_000,
            "include_model_tokens": True,
        },
    )
    result = estimate(agent)
    inputs, outputs = lines(result, service="agent")
    assert inputs.quantity == Decimal(100_000_000)  # 100k calls x 1,000 input tokens
    assert usd(inputs.monthly_micros) == Decimal("135.00")  # DeepSeek R1 input
    assert outputs.quantity == Decimal(50_000_000)  # 100k calls x 500 output tokens
    assert usd(outputs.monthly_micros) == Decimal("270.00")  # DeepSeek R1 output


def test_aurora_serverless_v2_prices_acu_and_storage() -> None:
    cluster = svc(
        "aurora",
        "aws_rds_cluster",
        config={"serverlessv2_scaling_configuration": [{"min_capacity": 0.5, "max_capacity": 4}]},
        usage={"acu": 1, "storage_gb": 100},
    )
    instance = svc("aurora-1", "aws_rds_cluster_instance", config={"instance_class": "db.serverless"})
    result = estimate(cluster, instance)
    acu, storage = lines(result, service="aurora")
    assert usd(acu.monthly_micros) == Decimal("87.60")  # 730 x 1 ACU x 0.12
    assert usd(storage.monthly_micros) == Decimal("10.00")  # 100 GB x 0.10
    assert lines(result, service="aurora-1") == []

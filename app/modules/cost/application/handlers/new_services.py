"""Request/storage pricing for the services added after the MVP eight."""

from decimal import Decimal

from app.modules.cost.application.bedrock_models import resolve_model
from app.modules.cost.application.handlers.base import config_num, config_str
from app.modules.cost.application.scope import PricingScope
from app.modules.cost.domain.inputs import ServiceSpec
from app.modules.cost.domain.value_objects import HOURS_PER_MONTH, CostCategory

AGENTCORE = "AmazonBedrockAgentCore"
APIGATEWAY = "AmazonApiGateway"
BEDROCK = "AmazonBedrock"
CLOUDFRONT = "AmazonCloudFront"
DYNAMODB = "AmazonDynamoDB"
ECR = "AmazonEC2ContainerRegistry"
ECS = "AmazonECS"
EVENTS = "AWSEvents"
KMS = "AWSKMS"
ROUTE53 = "AmazonRoute53"
SECRETS = "AWSSecretsManager"
S3 = "AmazonS3"
SNS = "AmazonSNS"

_READ_RATIO = Decimal("0.7")


def price_apigateway(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    scope.charge(
        service,
        label="HTTP API requests",
        category=CostCategory.REQUESTS,
        service_code=APIGATEWAY,
        sku_code="http.requests",
        quantity=usage.dec("requests_per_month"),
    )


def price_cloudfront(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    scope.charge(
        service,
        label="CloudFront HTTPS requests",
        category=CostCategory.REQUESTS,
        service_code=CLOUDFRONT,
        sku_code="requests.https",
        quantity=usage.dec("requests_per_month"),
    )
    scope.charge(
        service,
        label="CloudFront data transfer out",
        category=CostCategory.NETWORK,
        service_code=CLOUDFRONT,
        sku_code="transfer.out",
        quantity=usage.dec("egress_gb"),
    )


def price_dynamodb(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    requests = usage.dec("requests_per_month")
    read_ratio = usage.dec("read_ratio", _READ_RATIO)
    if not usage.has("read_ratio"):
        scope.assume("DynamoDB requests are 70% reads and 30% writes unless read_ratio is set.")
    scope.charge(
        service,
        label="DynamoDB read request units",
        category=CostCategory.REQUESTS,
        service_code=DYNAMODB,
        sku_code="read_units",
        quantity=requests * read_ratio,
    )
    scope.charge(
        service,
        label="DynamoDB write request units",
        category=CostCategory.REQUESTS,
        service_code=DYNAMODB,
        sku_code="write_units",
        quantity=requests * (1 - read_ratio),
    )
    scope.charge(
        service,
        label="DynamoDB table storage",
        category=CostCategory.STORAGE,
        service_code=DYNAMODB,
        sku_code="storage.standard",
        quantity=usage.dec("storage_gb"),
    )


def price_eventbridge(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    scope.charge(
        service,
        label="EventBridge published events",
        category=CostCategory.REQUESTS,
        service_code=EVENTS,
        sku_code="events",
        quantity=usage.dec("requests_per_month"),
    )


def price_route53(service: ServiceSpec, scope: PricingScope) -> None:
    zones = Decimal(str(config_num(service, "zone_count") or 1))
    scope.charge(
        service,
        label="Route 53 hosted zones",
        category=CostCategory.NETWORK,
        service_code=ROUTE53,
        sku_code="zone.month",
        quantity=zones,
    )


def price_sns(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    scope.charge(
        service,
        label="SNS publishes",
        category=CostCategory.REQUESTS,
        service_code=SNS,
        sku_code="publish.requests",
        quantity=usage.dec("requests_per_month"),
    )


def price_ecr(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    scope.charge(
        service,
        label="ECR image storage",
        category=CostCategory.STORAGE,
        service_code=ECR,
        sku_code="storage.standard",
        quantity=usage.dec("storage_gb"),
    )


def price_kms(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    keys = Decimal(str(config_num(service, "key_count") or 1))
    scope.charge(
        service,
        label="KMS customer-managed keys",
        category=CostCategory.OTHER,
        service_code=KMS,
        sku_code="key.month",
        quantity=keys,
    )
    scope.charge(
        service,
        label="KMS requests",
        category=CostCategory.REQUESTS,
        service_code=KMS,
        sku_code="requests",
        quantity=usage.dec("requests_per_month"),
    )


def price_secrets(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    secrets = Decimal(str(config_num(service, "secret_count") or 1))
    scope.charge(
        service,
        label="Secrets Manager secrets",
        category=CostCategory.OTHER,
        service_code=SECRETS,
        sku_code="secret.month",
        quantity=secrets,
    )
    scope.charge(
        service,
        label="Secrets Manager API calls",
        category=CostCategory.REQUESTS,
        service_code=SECRETS,
        sku_code="requests",
        quantity=usage.dec("requests_per_month"),
    )


def _running_tasks(service: ServiceSpec, scope: PricingScope) -> Decimal | None:
    """Sum of ``desired_count`` over the ECS services that run this task definition, or ``None``.

    A service names its task definition by handle (``task_definition = "orders-task"``), by the
    task's family, or by id; the cost input carries the handle as the service name.
    """
    names = {service.id, service.handle, service.name, str(service.config.get("family") or "")} - {""}
    total: Decimal | None = None
    for ecs in scope.graph.of_type("aws_ecs_service"):
        if str(ecs.config.get("task_definition") or "") not in names:
            continue
        desired = config_num(ecs, "desired_count")
        total = (total or Decimal(0)) + Decimal(str(desired if desired is not None else 1))
    return total


def price_ecs_task(service: ServiceSpec, scope: PricingScope) -> None:
    cpu = Decimal(str(config_num(service, "cpu") or 256))
    memory = Decimal(str(config_num(service, "memory") or 512))
    tasks = _running_tasks(service, scope)
    if tasks is None:
        tasks = Decimal(1)
        scope.assume("A task definition no ECS service runs is priced as one always-on Fargate task.")
    vcpu = cpu / 1024 * tasks
    gb = memory / 1024 * tasks
    scope.charge(
        service,
        label="Fargate vCPU hours",
        category=CostCategory.COMPUTE,
        service_code=ECS,
        sku_code="vcpu.hours",
        quantity=HOURS_PER_MONTH,
        multiplier=vcpu,
        explain=lambda f: f"{f} ({vcpu} vCPU across {tasks} task(s))",
    )
    scope.charge(
        service,
        label="Fargate GB hours",
        category=CostCategory.COMPUTE,
        service_code=ECS,
        sku_code="gb.hours",
        quantity=HOURS_PER_MONTH,
        multiplier=gb,
        explain=lambda f: f"{f} ({gb} GB across {tasks} task(s))",
    )


def price_bedrock_agent(service: ServiceSpec, scope: PricingScope) -> None:
    """Infrastructure sells separately; model tokens are opt-in and model-specific.

    The default estimate deliberately excludes inference: the foundation model and token volume
    vary per deployment. Set ``include_model_tokens`` (and optionally ``model``,
    ``model_calls_per_month``, ``input_tokens_per_month``, ``output_tokens_per_month``) on the
    service usage to add the model line.
    """
    usage = scope.usage(service)
    if not usage.flag("include_model_tokens", False):
        scope.assume(
            "Bedrock model inference is excluded: choose 'include model tokens' to price a "
            "specific model and token volume."
        )
        return
    requests = usage.dec("model_calls_per_month", usage.dec("requests_per_month"))
    if not usage.has("model_calls_per_month"):
        scope.assume(
            "Every workload request is assumed to call Bedrock; set model_calls_per_month to price "
            "only the requests that reach a model."
        )
    requested = config_str(service, "model", "") or config_str(service, "foundation_model", "")
    model = resolve_model(str(usage.values.get("model") or requested or ""))
    if not usage.values.get("model") and requested and model.id == "claude-3-5-sonnet":
        scope.assume(f"Unknown foundation model {requested!r}; priced as Claude 3.5 Sonnet.")
    scope.assume(f"Model inference uses {model.label} list rates.")
    input_tokens = usage.dec("input_tokens_per_month", requests * 1000)
    output_tokens = usage.dec("output_tokens_per_month", requests * 500)
    scope.charge(
        service,
        label=f"Bedrock model input tokens ({model.label})",
        category=CostCategory.COMPUTE,
        service_code=BEDROCK,
        sku_code=f"{model.id}.input",
        quantity=input_tokens,
    )
    scope.charge(
        service,
        label=f"Bedrock model output tokens ({model.label})",
        category=CostCategory.COMPUTE,
        service_code=BEDROCK,
        sku_code=f"{model.id}.output",
        quantity=output_tokens,
    )


def price_agentcore_runtime(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    hours = usage.dec("hours_per_month", HOURS_PER_MONTH)
    vcpu = usage.dec("vcpu", 2)
    memory_gb = usage.dec("memory_gb", 4)
    scope.assume(
        "AgentCore runtime is priced as 2 vCPU / 4 GB running all month; set hours_per_month, "
        "vcpu and memory_gb to match the workload."
    )
    scope.charge(
        service,
        label="AgentCore runtime vCPU hours",
        category=CostCategory.COMPUTE,
        service_code=AGENTCORE,
        sku_code="runtime.vcpu.hours",
        quantity=hours,
        multiplier=vcpu,
    )
    scope.charge(
        service,
        label="AgentCore runtime memory GB hours",
        category=CostCategory.COMPUTE,
        service_code=AGENTCORE,
        sku_code="runtime.gb.hours",
        quantity=hours,
        multiplier=memory_gb,
    )


def _price_agentcore_tool(service: ServiceSpec, scope: PricingScope, *, prefix: str, label: str) -> None:
    usage = scope.usage(service)
    hours = usage.dec("hours_per_month", 10)
    vcpu = usage.dec("vcpu", 1)
    memory_gb = usage.dec("memory_gb", 1)
    scope.assume(
        f"{label} sessions are priced as 10 active hours/month at 1 vCPU / 1 GB; set "
        "hours_per_month, vcpu and memory_gb to match the workload."
    )
    scope.charge(
        service,
        label=f"{label} vCPU hours",
        category=CostCategory.COMPUTE,
        service_code=AGENTCORE,
        sku_code=f"{prefix}.vcpu.hours",
        quantity=hours,
        multiplier=vcpu,
    )
    scope.charge(
        service,
        label=f"{label} memory GB hours",
        category=CostCategory.COMPUTE,
        service_code=AGENTCORE,
        sku_code=f"{prefix}.gb.hours",
        quantity=hours,
        multiplier=memory_gb,
    )


def price_agentcore_browser(service: ServiceSpec, scope: PricingScope) -> None:
    _price_agentcore_tool(service, scope, prefix="browser", label="AgentCore browser")


def price_agentcore_code(service: ServiceSpec, scope: PricingScope) -> None:
    _price_agentcore_tool(service, scope, prefix="code", label="AgentCore code interpreter")


def price_agentcore_gateway(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    scope.assume("Gateway tool calls follow the workload's requests_per_month.")
    scope.charge(
        service,
        label="AgentCore gateway invocations",
        category=CostCategory.REQUESTS,
        service_code=AGENTCORE,
        sku_code="gateway.invocations",
        quantity=usage.dec("requests_per_month"),
    )


def price_agentcore_memory(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    scope.charge(
        service,
        label="AgentCore memory storage",
        category=CostCategory.STORAGE,
        service_code=AGENTCORE,
        sku_code="memory.storage.gb.month",
        quantity=usage.dec("storage_gb"),
    )
    ingest = usage.dec("memory_ingest_gb")
    if ingest:
        scope.charge(
            service,
            label="AgentCore memory ingestion",
            category=CostCategory.REQUESTS,
            service_code=AGENTCORE,
            sku_code="memory.ingest.gb",
            quantity=ingest,
        )
    retrieve = usage.dec("memory_retrieve_gb")
    if retrieve:
        scope.charge(
            service,
            label="AgentCore memory retrieval",
            category=CostCategory.REQUESTS,
            service_code=AGENTCORE,
            sku_code="memory.retrieve.gb",
            quantity=retrieve,
        )


def price_s3vectors_bucket(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    scope.charge(
        service,
        label="S3 Vectors storage",
        category=CostCategory.STORAGE,
        service_code=S3,
        sku_code="vectors.storage",
        quantity=usage.dec("storage_gb"),
    )


def price_s3vectors_index(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    queries = usage.dec("vector_queries_per_month", usage.dec("requests_per_month") * Decimal("0.1"))
    if not usage.has("vector_queries_per_month"):
        scope.assume(
            "S3 Vectors query volume is 10% of requests_per_month unless vector_queries_per_month is set."
        )
    scope.charge(
        service,
        label="S3 Vectors query requests",
        category=CostCategory.REQUESTS,
        service_code=S3,
        sku_code="vectors.requests",
        quantity=queries,
    )

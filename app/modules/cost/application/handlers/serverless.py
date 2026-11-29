"""Lambda and SQS (rate cards: ``AWSLambda``, ``AWSQueueService``)."""

from decimal import Decimal

from app.modules.cost.application.handlers.base import config_bool, config_num
from app.modules.cost.application.scope import PricingScope, fmt_qty
from app.modules.cost.domain.inputs import ServiceSpec
from app.modules.cost.domain.value_objects import CostCategory

LAMBDA = "AWSLambda"
SQS = "AWSQueueService"
LAMBDA_FREE_REQUESTS = Decimal(1_000_000)
LAMBDA_FREE_GB_SECONDS = Decimal(400_000)
SQS_FREE_REQUESTS = Decimal(1_000_000)
SQS_CALLS_PER_MESSAGE = Decimal(3)  # send + receive + delete
_DEFAULT_MEMORY_MB = 128  # Terraform's default memory_size
_DEFAULT_DURATION_MS = 200


def _architecture(service: ServiceSpec) -> str:
    value = service.config.get("architectures")
    if isinstance(value, list) and value and value[0] == "arm64":
        return "arm64"
    return "x86_64"


def price_lambda(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    free = usage.flag("free_tier", True)
    requests = usage.dec("requests_per_month")
    memory_gb = Decimal(str(config_num(service, "memory_size") or _DEFAULT_MEMORY_MB)) / 1024
    duration_s = usage.dec("avg_duration_ms", _DEFAULT_DURATION_MS) / 1000
    if not usage.has("avg_duration_ms"):
        scope.assume(f"Lambda invocations average {_DEFAULT_DURATION_MS} ms unless avg_duration_ms is set.")
    if free:
        scope.assume("AWS always-free allowances are applied (Lambda, SQS, first 100 GB of egress).")
    billable_requests = max(Decimal(0), requests - (LAMBDA_FREE_REQUESTS if free else 0))
    scope.charge(
        service,
        label="Lambda requests",
        category=CostCategory.REQUESTS,
        service_code=LAMBDA,
        sku_code="requests",
        quantity=billable_requests,
        explain=lambda f: f"{f} (after {fmt_qty(LAMBDA_FREE_REQUESTS)} free)" if free else f,
    )
    gb_seconds = requests * memory_gb * duration_s
    billable_gb_s = max(Decimal(0), gb_seconds - (LAMBDA_FREE_GB_SECONDS if free else 0))
    arch = _architecture(service)
    scope.charge(
        service,
        label=f"Lambda compute ({arch}, {fmt_qty(memory_gb * 1024)} MB)",
        category=CostCategory.COMPUTE,
        service_code=LAMBDA,
        sku_code=f"compute.{arch}",
        quantity=billable_gb_s,
        hint=None if arch == "arm64" else "arm64 (Graviton) Lambda compute is about 20% cheaper.",
    )


def price_sqs(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    free = usage.flag("free_tier", True)
    fifo = config_bool(service, "fifo_queue")
    calls = usage.dec("requests_per_month") * usage.dec("calls_per_message", SQS_CALLS_PER_MESSAGE)
    scope.assume(
        "Each SQS message costs 3 API calls (send, receive, delete) unless calls_per_message is set."
    )
    scope.charge(
        service,
        label=f"SQS {'FIFO' if fifo else 'standard'} requests",
        category=CostCategory.REQUESTS,
        service_code=SQS,
        sku_code="requests.fifo" if fifo else "requests.standard",
        quantity=max(Decimal(0), calls - (SQS_FREE_REQUESTS if free else 0)),
    )

"""Log ingestion tax: compute that writes request logs to CloudWatch pays per GB ingested + stored."""

from decimal import Decimal

from app.modules.cost.application import kinds
from app.modules.cost.application.handlers.base import config_num
from app.modules.cost.application.scope import PricingScope
from app.modules.cost.domain.inputs import ServiceSpec
from app.modules.cost.domain.value_objects import CostCategory

RULE = "log_ingestion"
CLOUDWATCH = "AmazonCloudWatch"
_DEFAULT_KB_PER_REQUEST = Decimal(1)
_KB_PER_GB = Decimal(1024 * 1024)
_UNSET_RETENTION_MONTHS = Decimal(12)  # "never expire": show the bill after a year of growth


def _log_group(scope: PricingScope, service: ServiceSpec) -> ServiceSpec | None:
    return next((s for s in scope.graph.owned_by(service.id) if s.type_key == kinds.LOG_GROUP), None)


def log_ingestion(scope: PricingScope) -> None:
    for service in scope.graph.input.services:
        usage = scope.usage(service)
        if service.type_key not in kinds.LOGGING_COMPUTE and not usage.flag("logs_enabled", False):
            continue
        kb = usage.dec("log_kb_per_request", _DEFAULT_KB_PER_REQUEST)
        if not usage.has("log_kb_per_request"):
            scope.assume("Each request writes 1 KB of logs unless log_kb_per_request is set.")
        ingested_gb = usage.dec("requests_per_month") * kb / _KB_PER_GB
        if ingested_gb <= 0:
            continue
        group = _log_group(scope, service)
        owner = group or service
        scope.charge(
            owner,
            label=f"CloudWatch Logs ingestion ({service.name or service.id})",
            category=CostCategory.OBSERVABILITY,
            service_code=CLOUDWATCH,
            sku_code="logs.ingestion",
            quantity=ingested_gb,
            hidden=True,
            hint="Log only what you query: drop debug logs in production or sample them.",
            rule=RULE,
        )
        retention = config_num(group, "retention_in_days") if group else None
        if retention:
            months = min(Decimal(str(retention)) / 30, _UNSET_RETENTION_MONTHS)
            hint = None
        else:
            months = _UNSET_RETENTION_MONTHS
            hint = "Logs never expire by default; set retention_in_days so storage stops growing."
        retained = months.quantize(Decimal("0.1"))
        scope.charge(
            owner,
            label=f"CloudWatch Logs storage ({service.name or service.id})",
            category=CostCategory.OBSERVABILITY,
            service_code=CLOUDWATCH,
            sku_code="logs.storage",
            quantity=ingested_gb * months,
            hidden=True,
            hint=hint,
            rule=RULE,
            explain=lambda f: f"{f} (≈{retained} months retained)",  # noqa: B023 - called inside charge()
        )

"""Aurora Serverless v2: ACU-hours + storage; provisioned instances are a separate line."""

from decimal import Decimal

from app.modules.cost.application.handlers.base import config_num, config_str
from app.modules.cost.application.scope import PricingScope
from app.modules.cost.domain.inputs import ServiceSpec
from app.modules.cost.domain.value_objects import HOURS_PER_MONTH, CostCategory

RDS = "AmazonRDS"


def _capacity(service: ServiceSpec) -> Decimal:
    scaling = service.config.get("serverlessv2_scaling_configuration")
    if isinstance(scaling, list) and scaling and isinstance(scaling[0], dict):
        min_capacity = scaling[0].get("min_capacity")
        if isinstance(min_capacity, int | float):
            return Decimal(str(min_capacity))
    return Decimal("0.5")


def price_aurora_cluster(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    hours = usage.dec("hours_per_month", HOURS_PER_MONTH)
    acu = usage.dec("acu", _capacity(service))
    if not usage.has("acu"):
        scope.assume(
            "Aurora Serverless v2 is priced at its configured minimum capacity; set acu to the "
            "average ACUs actually consumed."
        )
    scope.charge(
        service,
        label="Aurora Serverless v2 ACU hours",
        category=CostCategory.COMPUTE,
        service_code=RDS,
        sku_code="aurora.acu.hours",
        quantity=hours,
        multiplier=acu,
    )
    scope.charge(
        service,
        label="Aurora storage",
        category=CostCategory.STORAGE,
        service_code=RDS,
        sku_code="aurora.storage",
        quantity=usage.dec("storage_gb", 100),
    )
    io = usage.dec("io_requests_per_month")
    if io:
        scope.charge(
            service,
            label="Aurora I/O requests",
            category=CostCategory.REQUESTS,
            service_code=RDS,
            sku_code="aurora.io.requests",
            quantity=io,
        )


def price_aurora_instance(service: ServiceSpec, scope: PricingScope) -> None:
    instance_class = config_str(service, "instance_class", "")
    if instance_class == "db.serverless":
        scope.assume("db.serverless instances are included in the Aurora Serverless v2 ACU charge.")
        return
    scope.gap(
        service,
        f"Aurora instance class '{instance_class or 'unset'}' is not priced yet; use db.serverless "
        "or add an instance rate.",
    )

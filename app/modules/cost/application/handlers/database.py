"""RDS instances (rate card: ``AmazonRDS``). The Multi-AZ standby and backup storage are priced by
the ``rds`` hidden-cost rule so they show up as separate, explained lines."""

from decimal import Decimal

from app.modules.cost.application.handlers.base import config_num, config_str
from app.modules.cost.application.scope import PricingScope
from app.modules.cost.domain.inputs import ServiceSpec
from app.modules.cost.domain.value_objects import HOURS_PER_MONTH, CostCategory

RDS = "AmazonRDS"
_ENGINE_FAMILY = {
    "postgres": "postgres",
    "postgresql": "postgres",
    "mysql": "mysql",
    "mariadb": "mysql",  # same on-demand rates as MySQL
}
_STORAGE_TYPES = {"gp2", "gp3", "io1"}


def rds_engine(service: ServiceSpec) -> str | None:
    return _ENGINE_FAMILY.get(config_str(service, "engine", "postgres").lower())


def rds_storage_gb(service: ServiceSpec, scope: PricingScope) -> Decimal:
    allocated = config_num(service, "allocated_storage")
    return Decimal(str(allocated)) if allocated else scope.usage(service).dec("storage_gb")


def rds_storage_type(service: ServiceSpec) -> str:
    storage_type = config_str(service, "storage_type", "gp2")
    return storage_type if storage_type in _STORAGE_TYPES else "gp2"


def price_db_instance(service: ServiceSpec, scope: PricingScope) -> None:
    engine = rds_engine(service)
    if engine is None:
        scope.gap(
            service,
            f"Engine '{service.config.get('engine')}' is not priced yet (supported: postgres, mysql, "
            "mariadb; Aurora and commercial engines are planned).",
        )
        return
    instance_class = config_str(service, "instance_class", "")
    if not instance_class:
        instance_class = "db.t3.micro"
        scope.assume(f"{service.name or service.id}: instance_class not set, priced as db.t3.micro.")
    hours = scope.usage(service).dec("hours_per_month", HOURS_PER_MONTH)
    scope.charge(
        service,
        label=f"RDS {engine} {instance_class} (single-AZ)",
        category=CostCategory.COMPUTE,
        service_code=RDS,
        sku_code=f"instance.{engine}.{instance_class}",
        quantity=hours,
    )
    storage_type = rds_storage_type(service)
    scope.charge(
        service,
        label=f"RDS {storage_type} storage",
        category=CostCategory.STORAGE,
        service_code=RDS,
        sku_code=f"storage.{storage_type}",
        quantity=rds_storage_gb(service, scope),
    )
    iops = config_num(service, "iops")
    if storage_type == "io1" and iops:
        scope.charge(
            service,
            label="RDS provisioned IOPS",
            category=CostCategory.STORAGE,
            service_code=RDS,
            sku_code="iops.io1",
            quantity=Decimal(str(iops)),
        )

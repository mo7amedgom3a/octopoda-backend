"""RDS hidden costs: the Multi-AZ standby (a second instance + storage) and backup storage beyond
the free allowance (100% of provisioned storage). Multi-AZ replication traffic itself is free."""

from decimal import Decimal

from app.modules.cost.application import kinds
from app.modules.cost.application.handlers.base import config_bool, config_num, config_str
from app.modules.cost.application.handlers.database import (
    RDS,
    rds_engine,
    rds_storage_gb,
    rds_storage_type,
)
from app.modules.cost.application.scope import PricingScope
from app.modules.cost.domain.value_objects import HOURS_PER_MONTH, CostCategory

RULE_MULTI_AZ = "rds_multi_az"
RULE_BACKUP = "rds_backup_storage"
_DEFAULT_RETENTION_DAYS = 7
_DAILY_CHANGE_RATE = Decimal("0.05")


def rds_hidden(scope: PricingScope) -> None:
    for db in scope.graph.of_type(kinds.DB_INSTANCE):
        engine = rds_engine(db)
        if engine is None:
            continue  # the handler already reported the gap
        storage_gb = rds_storage_gb(db, scope)
        if config_bool(db, "multi_az"):
            instance_class = config_str(db, "instance_class", "db.t3.micro")
            hint = "Multi-AZ doubles instance and storage cost; keep it for production databases only."
            scope.charge(
                db,
                label=f"Multi-AZ standby instance ({instance_class})",
                category=CostCategory.COMPUTE,
                service_code=RDS,
                sku_code=f"instance.{engine}.{instance_class}",
                quantity=scope.usage(db).dec("hours_per_month", HOURS_PER_MONTH),
                hidden=True,
                hint=hint,
                rule=RULE_MULTI_AZ,
            )
            scope.charge(
                db,
                label="Multi-AZ standby storage",
                category=CostCategory.STORAGE,
                service_code=RDS,
                sku_code=f"storage.{rds_storage_type(db)}",
                quantity=storage_gb,
                hidden=True,
                hint=hint,
                rule=RULE_MULTI_AZ,
            )
        retention = config_num(db, "backup_retention_period")
        days = Decimal(str(int(retention))) if retention is not None else Decimal(_DEFAULT_RETENTION_DAYS)
        if retention is None:
            scope.assume(
                f"RDS backups are retained {_DEFAULT_RETENTION_DAYS} days "
                "unless backup_retention_period is set."
            )
        if days <= 1:
            continue
        usage = scope.usage(db)
        if usage.has("backup_gb"):
            billable = max(Decimal(0), usage.dec("backup_gb") - storage_gb)
        else:
            scope.assume("RDS snapshots grow 5% of allocated storage per retained day beyond the first.")
            billable = storage_gb * _DAILY_CHANGE_RATE * (days - 1)
        if billable <= 0:
            continue
        scope.charge(
            db,
            label=f"Backup storage beyond free allowance ({days} days retention)",
            category=CostCategory.STORAGE,
            service_code=RDS,
            sku_code="backup.storage",
            quantity=billable,
            hidden=True,
            hint="Backup storage up to the database size is free; long retention on busy databases is not.",
            rule=RULE_BACKUP,
        )

"""EC2 instances and EBS volumes (rate card: ``AmazonEC2``)."""

from decimal import Decimal
from typing import Any

from app.modules.cost.application.handlers.base import config_num, config_str
from app.modules.cost.application.scope import PricingScope
from app.modules.cost.domain.inputs import ServiceSpec
from app.modules.cost.domain.value_objects import HOURS_PER_MONTH, CostCategory

EC2 = "AmazonEC2"
GP3_FREE_IOPS = Decimal(3000)
GP3_FREE_THROUGHPUT = Decimal(125)
_PROVISIONED_IOPS_TYPES = {"io1", "io2"}


def price_instance(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    instance_type = config_str(service, "instance_type", "")
    if not instance_type:
        instance_type = "t3.micro"
        scope.assume(f"{service.name or service.id}: instance_type not set, priced as t3.micro.")
    count = usage.dec("count", Decimal(str(config_num(service, "count") or 1)))
    hours = usage.dec("hours_per_month", HOURS_PER_MONTH)
    scope.charge(
        service,
        label=f"EC2 {instance_type} (Linux, on-demand)",
        category=CostCategory.COMPUTE,
        service_code=EC2,
        sku_code=f"instance.{instance_type}",
        quantity=hours,
        multiplier=count,
    )
    root: Any = service.config.get("root_block_device")
    if isinstance(root, list):
        root = root[0] if root else {}
    root = root if isinstance(root, dict) else {}
    size = Decimal(str(root.get("volume_size") or 8))
    volume_type = str(root.get("volume_type") or "gp3")
    scope.charge(
        service,
        label=f"Root volume {volume_type} {size} GB",
        category=CostCategory.STORAGE,
        service_code=EC2,
        sku_code=f"ebs.{volume_type}.storage",
        quantity=size,
        multiplier=count,
    )


def price_ebs_volume(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    volume_type = config_str(service, "type", "gp3")
    size = Decimal(str(config_num(service, "size") or usage.dec("storage_gb")))
    scope.charge(
        service,
        label=f"EBS {volume_type} storage",
        category=CostCategory.STORAGE,
        service_code=EC2,
        sku_code=f"ebs.{volume_type}.storage",
        quantity=size,
    )
    iops = Decimal(str(config_num(service, "iops") or 0))
    if volume_type == "gp3":
        throughput = Decimal(str(config_num(service, "throughput") or GP3_FREE_THROUGHPUT))
        if iops > GP3_FREE_IOPS:
            scope.charge(
                service,
                label="EBS gp3 provisioned IOPS above 3,000",
                category=CostCategory.STORAGE,
                service_code=EC2,
                sku_code="ebs.gp3.iops",
                quantity=iops - GP3_FREE_IOPS,
                hidden=True,
                rule="ebs_gp3_overage",
                hint="gp3 includes 3,000 IOPS; only provision more if a benchmark needs it.",
            )
        if throughput > GP3_FREE_THROUGHPUT:
            scope.charge(
                service,
                label="EBS gp3 throughput above 125 MiB/s",
                category=CostCategory.STORAGE,
                service_code=EC2,
                sku_code="ebs.gp3.throughput",
                quantity=throughput - GP3_FREE_THROUGHPUT,
                hidden=True,
                rule="ebs_gp3_overage",
                hint="gp3 includes 125 MiB/s of throughput at no charge.",
            )
    elif volume_type in _PROVISIONED_IOPS_TYPES and iops > 0:
        scope.charge(
            service,
            label=f"EBS {volume_type} provisioned IOPS",
            category=CostCategory.STORAGE,
            service_code=EC2,
            sku_code=f"ebs.{volume_type}.iops",
            quantity=iops,
            hint="gp3 offers up to 16,000 IOPS far cheaper than io1/io2 for most workloads.",
        )

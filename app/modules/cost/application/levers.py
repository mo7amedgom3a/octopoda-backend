"""Cost levers: the inputs a person can turn to see how a service's monthly cost moves.

A lever names exactly what a handler (or hidden rule) reads, so turning it always changes the
price the same way the engine computes it:

* ``source="config"``: a Terraform attribute on the component (``instance_type``,
  ``root_block_device.0.volume_size``). Applying it becomes a proposal on the architecture.
* ``source="usage"``: a workload assumption (``requests_per_month``, ``count``) the graph does not
  hold. Applying it stores it as the architecture's usage assumptions.

``levers_for`` resolves each lever's current value (config, else resolved usage, else the
handler's default) and, for enum levers, the options priced in the region with their unit rate.
``GLOBAL_LEVERS`` are the estimate-wide usage overrides (profile values).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import StrEnum
from typing import Any

from app.modules.cost.application import kinds
from app.modules.cost.application.handlers.compute import EC2
from app.modules.cost.application.handlers.database import RDS, rds_engine
from app.modules.cost.application.usage import resolve_usage
from app.modules.cost.domain.inputs import ServiceSpec
from app.modules.cost.domain.repositories import PriceBook
from app.modules.cost.domain.value_objects import HOURS_PER_MONTH, UsageProfile


class LeverKind(StrEnum):
    ENUM = "enum"
    INT = "int"
    NUMBER = "number"
    BOOL = "bool"


class LeverSource(StrEnum):
    CONFIG = "config"
    USAGE = "usage"


#: ``(service_code, sku prefix, suffix)`` whose codes are an enum lever's options.
OptionSource = Callable[[ServiceSpec], tuple[str, str, str] | None]


@dataclass(frozen=True, slots=True)
class Lever:
    key: str
    label: str
    kind: LeverKind
    source: LeverSource
    #: Config: dotted attribute path (``0`` indexes a list). Usage: the usage key.
    path: str
    default: Any
    unit: str = ""
    minimum: Decimal | None = None
    maximum: Decimal | None = None
    step: Decimal | None = None
    #: Sensitivity points spread geometrically (request volumes, storage) instead of linearly.
    log_scale: bool = False
    #: A workload volume: scaled by the low/high range factors.
    volume: bool = False
    #: Fixed enum options; ``option_source`` lists them from the price book instead.
    options: tuple[str, ...] = ()
    option_source: OptionSource | None = None
    #: Stored as a one-element list (Lambda ``architectures = ["arm64"]``).
    as_list: bool = False
    #: Stored as a string (Fargate ``memory = "1024"``).
    as_text: bool = False
    #: A usage key the handler falls back to when this one is unset (``processed_gb`` → egress).
    fallback: str | None = None


@dataclass(frozen=True, slots=True)
class LeverOption:
    value: str
    #: USD per billing unit in the region, when the option is one SKU (instance types).
    unit_price: Decimal | None = None


@dataclass(frozen=True, slots=True)
class LeverState:
    """A lever on one service: the definition plus its current value and priced options."""

    lever: Lever
    service_id: str
    current: Any
    is_set: bool
    options: tuple[LeverOption, ...] = field(default_factory=tuple)

    def ordered_values(self) -> list[Any]:
        """Enum options cheapest → dearest (by unit price, then name); bool is ``[False, True]``."""
        if self.lever.kind == LeverKind.BOOL:
            return [False, True]
        ranked = sorted(
            self.options,
            key=lambda o: (o.unit_price is None, o.unit_price or Decimal(0), _natural(o.value)),
        )
        return [o.value for o in ranked]


# --- path helpers -------------------------------------------------------------------------------


def get_path(config: Mapping[str, Any], path: str) -> Any:
    node: Any = config
    for part in path.split("."):
        if isinstance(node, list):
            index = int(part) if part.isdigit() else -1
            node = node[index] if 0 <= index < len(node) else None
        elif isinstance(node, Mapping):
            node = node.get(part)
        else:
            return None
        if node is None:
            return None
    return node


def set_path(config: Mapping[str, Any], path: str, value: Any) -> dict[str, Any]:
    """A deep copy of ``config`` with ``path`` set, creating lists/objects on the way."""
    root: dict[str, Any] = _copy(dict(config))
    parts = path.split(".")
    node: Any = root
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        next_is_index = not last and parts[index + 1].isdigit()
        if isinstance(node, list):
            position = int(part)
            while len(node) <= position:
                node.append([] if next_is_index else {})
            if last:
                node[position] = value
            else:
                if not isinstance(node[position], dict | list):
                    node[position] = [] if next_is_index else {}
                node = node[position]
        elif last:
            node[part] = value
        else:
            child = node.get(part)
            if not isinstance(child, dict | list):
                child = [] if next_is_index else {}
                node[part] = child
            node = child
    return root


def _copy(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _copy(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_copy(v) for v in value]
    return value


def _natural(value: str) -> tuple[Any, ...]:
    return tuple(int(p) if p.isdigit() else p for p in value.replace(".", " ").split())


# --- definitions --------------------------------------------------------------------------------


def _d(value: float | int | str) -> Decimal:
    return Decimal(str(value))


def _usage(
    key: str,
    label: str,
    default: Any,
    *,
    unit: str = "",
    kind: LeverKind = LeverKind.NUMBER,
    minimum: float | int = 0,
    maximum: float | int | None = None,
    step: float | int | None = None,
    log_scale: bool = False,
    volume: bool = False,
    fallback: str | None = None,
) -> Lever:
    return Lever(
        key=key,
        label=label,
        kind=kind,
        source=LeverSource.USAGE,
        path=key,
        default=default,
        unit=unit,
        minimum=_d(minimum),
        maximum=_d(maximum) if maximum is not None else None,
        step=_d(step) if step is not None else None,
        log_scale=log_scale,
        volume=volume,
        fallback=fallback,
    )


def _ec2_instances(_: ServiceSpec) -> tuple[str, str, str]:
    return (EC2, "instance.", "")


def _rds_instances(service: ServiceSpec) -> tuple[str, str, str] | None:
    engine = rds_engine(service)
    return (RDS, f"instance.{engine}.", "") if engine else None


def _ebs_types(_: ServiceSpec) -> tuple[str, str, str]:
    return (EC2, "ebs.", ".storage")


REQUESTS = _usage(
    "requests_per_month",
    "Requests / month",
    0,
    unit="requests",
    maximum=10_000_000_000,
    log_scale=True,
    volume=True,
)
STORAGE = _usage("storage_gb", "Stored data", 0, unit="GB", maximum=100_000, log_scale=True, volume=True)
EGRESS = _usage("egress_gb", "Internet egress", 0, unit="GB", maximum=1_000_000, log_scale=True, volume=True)
EDGE = _usage("edge_gb", "CDN / edge transfer", 0, unit="GB", maximum=1_000_000, log_scale=True, volume=True)
HOURS = _usage(
    "hours_per_month",
    "Hours running / month",
    int(HOURS_PER_MONTH),
    unit="h",
    maximum=int(HOURS_PER_MONTH),
    step=1,
)

#: Estimate-wide workload levers (the usage profile's values).
GLOBAL_LEVERS: tuple[Lever, ...] = (REQUESTS, STORAGE, EGRESS, EDGE)

LEVERS: dict[str, tuple[Lever, ...]] = {
    kinds.INSTANCE: (
        Lever(
            "instance_type",
            "Instance type",
            LeverKind.ENUM,
            LeverSource.CONFIG,
            "instance_type",
            "t3.micro",
            option_source=_ec2_instances,
        ),
        _usage("count", "Instances", 1, kind=LeverKind.INT, minimum=0, maximum=100, step=1),
        HOURS,
        Lever(
            "root_volume_size",
            "Root volume size",
            LeverKind.INT,
            LeverSource.CONFIG,
            "root_block_device.0.volume_size",
            8,
            unit="GB",
            minimum=_d(8),
            maximum=_d(16_384),
            step=_d(1),
            log_scale=True,
        ),
        Lever(
            "root_volume_type",
            "Root volume type",
            LeverKind.ENUM,
            LeverSource.CONFIG,
            "root_block_device.0.volume_type",
            "gp3",
            option_source=_ebs_types,
        ),
    ),
    kinds.EBS_VOLUME: (
        Lever(
            "type", "Volume type", LeverKind.ENUM, LeverSource.CONFIG, "type", "gp3", option_source=_ebs_types
        ),
        Lever(
            "size",
            "Size",
            LeverKind.INT,
            LeverSource.CONFIG,
            "size",
            100,
            unit="GB",
            minimum=_d(1),
            maximum=_d(16_384),
            step=_d(1),
            log_scale=True,
        ),
        Lever(
            "iops",
            "Provisioned IOPS",
            LeverKind.INT,
            LeverSource.CONFIG,
            "iops",
            3000,
            minimum=_d(3000),
            maximum=_d(64_000),
            step=_d(500),
        ),
        Lever(
            "throughput",
            "Throughput",
            LeverKind.INT,
            LeverSource.CONFIG,
            "throughput",
            125,
            unit="MiB/s",
            minimum=_d(125),
            maximum=_d(1000),
            step=_d(25),
        ),
    ),
    kinds.DB_INSTANCE: (
        Lever(
            "instance_class",
            "Instance class",
            LeverKind.ENUM,
            LeverSource.CONFIG,
            "instance_class",
            "db.t3.micro",
            option_source=_rds_instances,
        ),
        Lever(
            "allocated_storage",
            "Storage",
            LeverKind.INT,
            LeverSource.CONFIG,
            "allocated_storage",
            20,
            unit="GB",
            minimum=_d(20),
            maximum=_d(65_536),
            step=_d(10),
            log_scale=True,
        ),
        Lever(
            "storage_type",
            "Storage type",
            LeverKind.ENUM,
            LeverSource.CONFIG,
            "storage_type",
            "gp2",
            options=("gp2", "gp3", "io1"),
        ),
        Lever("multi_az", "Multi-AZ standby", LeverKind.BOOL, LeverSource.CONFIG, "multi_az", False),
        Lever(
            "backup_retention_period",
            "Backup retention",
            LeverKind.INT,
            LeverSource.CONFIG,
            "backup_retention_period",
            7,
            unit="days",
            minimum=_d(0),
            maximum=_d(35),
            step=_d(1),
        ),
        HOURS,
    ),
    "aws_rds_cluster": (
        Lever(
            "min_capacity",
            "Minimum capacity",
            LeverKind.NUMBER,
            LeverSource.CONFIG,
            "serverlessv2_scaling_configuration.0.min_capacity",
            0.5,
            unit="ACU",
            minimum=_d(0),
            maximum=_d(256),
            step=_d("0.5"),
        ),
        _usage("acu", "Average capacity used", 0.5, unit="ACU", maximum=256, step=0.5),
        _usage("storage_gb", "Stored data", 100, unit="GB", maximum=128_000, log_scale=True, volume=True),
        _usage(
            "io_requests_per_month",
            "I/O requests / month",
            0,
            unit="requests",
            maximum=100_000_000_000,
            log_scale=True,
            volume=True,
        ),
    ),
    kinds.LAMBDA: (
        Lever(
            "memory_size",
            "Memory",
            LeverKind.INT,
            LeverSource.CONFIG,
            "memory_size",
            128,
            unit="MB",
            minimum=_d(128),
            maximum=_d(10_240),
            step=_d(64),
        ),
        Lever(
            "architecture",
            "Architecture",
            LeverKind.ENUM,
            LeverSource.CONFIG,
            "architectures",
            "x86_64",
            options=("arm64", "x86_64"),
            as_list=True,
        ),
        REQUESTS,
        _usage(
            "avg_duration_ms", "Average duration", 200, unit="ms", minimum=1, maximum=900_000, log_scale=True
        ),
    ),
    kinds.SQS_QUEUE: (
        replace(REQUESTS, label="Messages / month", unit="messages"),
        Lever("fifo_queue", "FIFO queue", LeverKind.BOOL, LeverSource.CONFIG, "fifo_queue", False),
    ),
    kinds.S3_BUCKET: (
        STORAGE,
        _usage(
            "s3_requests_per_month",
            "Requests / month",
            0,
            unit="requests",
            maximum=10_000_000_000,
            log_scale=True,
            volume=True,
            fallback="requests_per_month",
        ),
        _usage("write_ratio", "Share of writes", 0.2, minimum=0, maximum=1, step=0.05),
    ),
    kinds.LOAD_BALANCER: (
        HOURS,
        REQUESTS,
        _usage(
            "processed_gb",
            "Processed data",
            0,
            unit="GB",
            maximum=1_000_000,
            log_scale=True,
            volume=True,
            fallback="egress_gb",
        ),
    ),
    kinds.NAT_GATEWAY: (HOURS,),
    kinds.DYNAMODB_TABLE: (
        REQUESTS,
        _usage("read_ratio", "Share of reads", 0.7, minimum=0, maximum=1, step=0.05),
        STORAGE,
    ),
    "aws_apigatewayv2_api": (REQUESTS,),
    "aws_cloudfront_distribution": (REQUESTS, EGRESS),
    "aws_cloudwatch_event_bus": (replace(REQUESTS, label="Events / month", unit="events"),),
    "aws_sns_topic": (replace(REQUESTS, label="Messages / month", unit="messages"),),
    "aws_ecr_repository": (STORAGE,),
    "aws_kms_key": (REQUESTS,),
    "aws_secretsmanager_secret": (REQUESTS,),
    "aws_ecs_task_definition": (
        Lever(
            "cpu",
            "Task CPU",
            LeverKind.ENUM,
            LeverSource.CONFIG,
            "cpu",
            "256",
            unit="CPU units",
            options=("256", "512", "1024", "2048", "4096", "8192", "16384"),
        ),
        Lever(
            "memory",
            "Task memory",
            LeverKind.INT,
            LeverSource.CONFIG,
            "memory",
            512,
            unit="MB",
            minimum=_d(512),
            maximum=_d(122_880),
            step=_d(512),
            as_text=True,
        ),
    ),
    "aws_ecs_service": (
        Lever(
            "desired_count",
            "Running tasks",
            LeverKind.INT,
            LeverSource.CONFIG,
            "desired_count",
            1,
            minimum=_d(0),
            maximum=_d(100),
            step=_d(1),
        ),
    ),
    "aws_bedrockagentcore_gateway": (REQUESTS,),
}


# --- resolution ---------------------------------------------------------------------------------


def _current(lever: Lever, service: ServiceSpec, usage: Mapping[str, Any]) -> tuple[Any, bool]:
    if lever.source == LeverSource.CONFIG:
        value = get_path(service.config, lever.path)
        if lever.as_list and isinstance(value, list):
            value = value[0] if value else None
        if value is None and lever.key == "count":
            value = service.config.get("count")
        return (value, True) if value is not None else (lever.default, False)
    if lever.key == "count" and lever.path not in usage and service.config.get("count") is not None:
        return service.config["count"], True
    for key in (lever.path, lever.fallback):
        if key and usage.get(key) is not None:
            value = usage[key]
            return (float(value) if isinstance(value, Decimal) else value), lever.path in service.usage
    return lever.default, False


def _options(
    lever: Lever, service: ServiceSpec, book: PriceBook | None, region: str
) -> tuple[LeverOption, ...]:
    if lever.kind != LeverKind.ENUM:
        return ()
    if lever.option_source is None or book is None:
        return tuple(LeverOption(value) for value in lever.options)
    source = lever.option_source(service)
    if source is None:
        return ()
    service_code, prefix, suffix = source
    options = []
    for code, sku in book.codes(service_code, region, prefix):
        if not code.endswith(suffix):
            continue
        value = code[len(prefix) : len(code) - len(suffix) if suffix else None]
        if not value or ("." in value and suffix):
            continue
        rate = sku.tiers[0].rate if sku.tiers else None
        options.append(LeverOption(value, rate))
    return tuple(options)


def levers_for(
    service: ServiceSpec,
    *,
    profile: UsageProfile,
    usage_overrides: Mapping[str, Any],
    book: PriceBook | None = None,
    region: str = "",
) -> list[LeverState]:
    usage = resolve_usage(profile, usage_overrides, service.usage).values
    states = []
    for lever in LEVERS.get(service.type_key, ()):
        current, is_set = _current(lever, service, usage)
        states.append(
            LeverState(
                lever=lever,
                service_id=service.id,
                current=current,
                is_set=is_set,
                options=_options(lever, service, book, region or service.region or ""),
            )
        )
    return states


def global_levers(profile: UsageProfile, usage_overrides: Mapping[str, Any]) -> list[LeverState]:
    usage = resolve_usage(profile, usage_overrides, {}).values
    return [
        LeverState(
            lever=lever,
            service_id="",
            current=float(usage[lever.path]),
            is_set=lever.path in usage_overrides,
        )
        for lever in GLOBAL_LEVERS
    ]


def find_lever(type_key: str, key: str) -> Lever | None:
    return next((lever for lever in LEVERS.get(type_key, ()) if lever.key == key), None)


def find_global(key: str) -> Lever | None:
    return next((lever for lever in GLOBAL_LEVERS if lever.key == key), None)


def coerce(lever: Lever, value: Any) -> Any:
    """A lever value from the API, checked and typed; raises ``ValueError`` when out of range."""
    if lever.kind == LeverKind.BOOL:
        if not isinstance(value, bool):
            raise ValueError(f"{lever.key} must be true or false")
        return value
    if lever.kind == LeverKind.ENUM:
        if not isinstance(value, str | int) or isinstance(value, bool) or not str(value):
            raise ValueError(f"{lever.key} must be one of its options")
        text = str(value)
        if lever.options and not lever.option_source and text not in lever.options:
            raise ValueError(f"{lever.key} must be one of {', '.join(lever.options)}")
        return text
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise ValueError(f"{lever.key} must be a number")
    try:
        number = Decimal(str(value))
    except ArithmeticError as exc:
        raise ValueError(f"{lever.key} must be a number") from exc
    if not number.is_finite():
        raise ValueError(f"{lever.key} must be a number")
    if lever.minimum is not None and number < lever.minimum:
        raise ValueError(f"{lever.key} must be at least {lever.minimum}")
    if lever.maximum is not None and number > lever.maximum:
        raise ValueError(f"{lever.key} must be at most {lever.maximum}")
    if lever.kind == LeverKind.INT:
        return int(number)
    return float(number)


def stored(lever: Lever, value: Any) -> Any:
    """How a coerced value is written into config (lists, Fargate's string cpu)."""
    if lever.as_text:
        value = str(value)
    return [value] if lever.as_list else value


def apply_levers(service: ServiceSpec, values: Mapping[str, Any]) -> ServiceSpec:
    """``service`` with lever values (already coerced) written into its config or usage."""
    config = dict(service.config)
    usage = dict(service.usage)
    for key, value in values.items():
        lever = find_lever(service.type_key, key)
        if lever is None:
            continue
        if lever.source == LeverSource.CONFIG:
            config = set_path(config, lever.path, stored(lever, value))
        else:
            usage[lever.path] = value
    return replace(service, config=config, usage=usage)


__all__ = [
    "GLOBAL_LEVERS",
    "LEVERS",
    "Lever",
    "LeverKind",
    "LeverOption",
    "LeverSource",
    "LeverState",
    "apply_levers",
    "coerce",
    "find_global",
    "find_lever",
    "get_path",
    "global_levers",
    "levers_for",
    "set_path",
    "stored",
]

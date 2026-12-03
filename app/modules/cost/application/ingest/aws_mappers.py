"""AWS Price List rows → engine SKUs.

Each offer has one mapper: ``(row) -> ParsedPrice | None``. A mapper keeps only the rows the
handlers price and gives them the **same SKU codes the rate cards use**, so an ingested price
replaces its rate-card fallback in place. Everything else in the file (tens of thousands of
rows for EC2) is dropped.

Facts these rules rely on (checked against the us-east-1 files, version 2026-11-25):

- columns: ``TermType``, ``usageType``, ``operation``, ``Unit``, ``StartingRange``/``EndingRange``
  (``Inf`` = unbounded), ``PricePerUnit``, plus per-offer product attributes;
- ``usageType`` carries a region prefix outside us-east-1 (``USW2-``, ``EU-``, ``APN1-`` ...) and
  sometimes inside it too (``USE1-``); free tiers are separate ``Global-…`` rows (ignored: the
  engine applies always-free allowances itself);
- NAT gateway prices are in the ``AmazonEC2`` offer although the engine files them under
  ``AmazonVPC``.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

_REGION_PREFIX = re.compile(r"^(?:[A-Z]{2,4}\d|EU)-")
#: KMS and a few older offers use the long region form in ``usageType`` (``us-east-1-KMS-Keys``).
_LONG_REGION_PREFIX = re.compile(r"^(?:us|eu|ap|ca|sa|me|af|il|cn)-[a-z]+-\d-")


@dataclass(frozen=True, slots=True)
class ParsedPrice:
    service_code: str
    sku_code: str
    unit: str
    start: Decimal
    end: Decimal | None
    rate: Decimal
    attributes: dict[str, Any] = field(default_factory=dict)


Mapper = Callable[[dict[str, str]], ParsedPrice | None]


def usage_type(row: dict[str, str]) -> str:
    """``usageType`` without its region prefix (``USW2-BoxUsage:t3.micro`` → ``BoxUsage:t3.micro``)."""
    value = _REGION_PREFIX.sub("", row.get("usageType", ""), count=1)
    return _LONG_REGION_PREFIX.sub("", value, count=1)


def _decimal(value: str) -> Decimal | None:
    try:
        return Decimal(value)
    except (InvalidOperation, ValueError):
        return None


def price(row: dict[str, str], service_code: str, sku_code: str, **attributes: Any) -> ParsedPrice | None:
    rate = _decimal(row.get("PricePerUnit", ""))
    start = _decimal(row.get("StartingRange", "0") or "0")
    end_raw = row.get("EndingRange", "Inf") or "Inf"
    end = None if end_raw == "Inf" else _decimal(end_raw)
    if rate is None or start is None or (end_raw != "Inf" and end is None):
        return None
    return ParsedPrice(
        service_code=service_code,
        sku_code=sku_code,
        unit=row.get("Unit", ""),
        start=start,
        end=end,
        rate=rate,
        attributes=attributes,
    )


# --- per offer ---------------------------------------------------------------------------------

_LAMBDA = {
    "Request": "requests",
    "Lambda-GB-Second": "compute.x86_64",
    "Lambda-GB-Second-ARM": "compute.arm64",
}


def lambda_mapper(row: dict[str, str]) -> ParsedPrice | None:
    code = _LAMBDA.get(usage_type(row))
    return price(row, "AWSLambda", code) if code else None


_SQS = {"Standard": "requests.standard", "FIFO (first-in, first-out)": "requests.fifo"}


def sqs_mapper(row: dict[str, str]) -> ParsedPrice | None:
    # Usage types differ by region (us-east-1 "Requests-RBP", us-west-2 "USW2-Requests-Tier1");
    # the Queue Type column is stable. The free tier is a "Global-" row with Queue Type "Any".
    if row.get("Product Family") != "API Request" or usage_type(row).startswith("Global-"):
        return None
    code = _SQS.get(row.get("Queue Type", ""))
    return price(row, "AWSQueueService", code) if code else None


def s3_mapper(row: dict[str, str]) -> ParsedPrice | None:
    usage = usage_type(row)
    if usage == "TimedStorage-ByteHrs" and row.get("Volume Type") == "Standard":
        return price(row, "AmazonS3", "storage.standard")
    if usage == "Vectors-TimedStorage-ByteHrs":
        return price(row, "AmazonS3", "vectors.storage")
    if usage == "Vectors-Request-Tier1":
        return price(row, "AmazonS3", "vectors.requests")
    if usage == "Vectors-Put-Bytes":
        return price(row, "AmazonS3", "vectors.put.gb")
    if row.get("Product Family") == "API Request":
        code = {"Requests-Tier1": "requests.tier1", "Requests-Tier2": "requests.tier2"}.get(usage)
        return price(row, "AmazonS3", code) if code else None
    return None


def apigateway_mapper(row: dict[str, str]) -> ParsedPrice | None:
    if usage_type(row) == "ApiGatewayHttpRequest":
        return price(row, "AmazonApiGateway", "http.requests")
    return None


def sns_mapper(row: dict[str, str]) -> ParsedPrice | None:
    if row.get("Product Family") == "API Request" and usage_type(row) == "Requests-Tier1":
        return price(row, "AmazonSNS", "publish.requests")
    return None


def ecr_mapper(row: dict[str, str]) -> ParsedPrice | None:
    if usage_type(row) == "TimedStorage-ByteHrs" and row.get("Product Family") == "EC2 Container Registry":
        return price(row, "AmazonECR", "storage.standard")
    return None


def ecs_mapper(row: dict[str, str]) -> ParsedPrice | None:
    usage = usage_type(row)
    code = {
        "Fargate-vCPU-Hours:perCPU": "vcpu.hours",
        "Fargate-GB-Hours": "gb.hours",
    }.get(usage)
    return price(row, "AmazonECS", code) if code else None


def events_mapper(row: dict[str, str]) -> ParsedPrice | None:
    if usage_type(row) == "Event-64K-Chunks" and row.get("operation") == "PutEvents":
        return price(row, "AWSEvents", "events")
    return None


def kms_mapper(row: dict[str, str]) -> ParsedPrice | None:
    usage = usage_type(row)
    code = {"KMS-Keys": "key.month", "KMS-Requests": "requests"}.get(usage)
    return price(row, "AWSKMS", code) if code else None


def secrets_mapper(row: dict[str, str]) -> ParsedPrice | None:
    usage = usage_type(row)
    code = {
        "AWSSecretsManager-Secrets": "secret.month",
        "AWSSecretsManagerAPIRequest": "requests",
    }.get(usage)
    return price(row, "AWSSecretsManager", code) if code else None


def dynamodb_mapper(row: dict[str, str]) -> ParsedPrice | None:
    usage = usage_type(row)
    if usage == "ReadRequestUnits":
        return price(row, "AmazonDynamoDB", "read_units")
    if usage == "WriteRequestUnits":
        return price(row, "AmazonDynamoDB", "write_units")
    if usage == "TimedStorage-ByteHrs" and row.get("Product Family") == "Database Storage":
        return price(row, "AmazonDynamoDB", "storage.standard")
    return None


_AGENTCORE = {
    "Runtime:Consumption-based:vCPU-v2-x86": "runtime.vcpu.hours",
    "Runtime:Consumption-based:Memory-v2-x86": "runtime.gb.hours",
    "BrowserTool:Consumption-based:vCPU": "browser.vcpu.hours",
    "BrowserTool:Consumption-based:Memory": "browser.gb.hours",
    "CodeInterpreter:Consumption-based:vCPU": "code.vcpu.hours",
    "CodeInterpreter:Consumption-based:Memory": "code.gb.hours",
    "Gateway:Consumption-based:API-Invocations": "gateway.invocations",
    "Memory:Consumption-based:STM-Storage": "memory.storage.gb.month",
    "Memory:Consumption-based:STM-Ingest": "memory.ingest.gb",
    "Memory:Consumption-based:STM-Read": "memory.retrieve.gb",
}


def agentcore_mapper(row: dict[str, str]) -> ParsedPrice | None:
    code = _AGENTCORE.get(usage_type(row))
    return price(row, "AmazonBedrockAgentCore", code) if code else None


_ELB = {
    ("Load Balancer-Application", "LoadBalancerUsage"): "alb.hours",
    ("Load Balancer-Application", "LCUUsage"): "alb.lcu",
    ("Load Balancer-Network", "LoadBalancerUsage"): "nlb.hours",
    ("Load Balancer-Network", "LCUUsage"): "nlb.lcu",
}


def elb_mapper(row: dict[str, str]) -> ParsedPrice | None:
    code = _ELB.get((row.get("Product Family", ""), usage_type(row)))
    return price(row, "AWSELB", code) if code else None


_VPC = {
    "PublicIPv4:InUseAddress": "public_ipv4.hours",
    "VpcEndpoint-Hours": "endpoint.interface.hours",
    "VpcEndpoint-Bytes": "endpoint.interface.bytes",
}


def vpc_mapper(row: dict[str, str]) -> ParsedPrice | None:
    code = _VPC.get(usage_type(row))
    return price(row, "AmazonVPC", code) if code else None


def cloudwatch_mapper(row: dict[str, str]) -> ParsedPrice | None:
    usage = usage_type(row)
    if usage == "DataProcessing-Bytes" and row.get("operation") == "PutLogEvents":
        return price(row, "AmazonCloudWatch", "logs.ingestion")
    if usage == "TimedStorage-ByteHrs" and row.get("Product Family") == "Storage Snapshot":
        return price(row, "AmazonCloudWatch", "logs.storage")
    return None


def data_transfer_mapper(row: dict[str, str]) -> ParsedPrice | None:
    usage = usage_type(row)
    if usage == "DataTransfer-Out-Bytes" and row.get("Transfer Type") == "AWS Outbound":
        return price(row, "AWSDataTransfer", "internet.out")
    if usage == "DataTransfer-Regional-Bytes" and row.get("Transfer Type") == "IntraRegion":
        return price(row, "AWSDataTransfer", "inter_az")
    return None


_RDS_ENGINES = {"PostgreSQL": "postgres", "MySQL": "mysql"}
_RDS_STORAGE = {
    "RDS:GP2-Storage": "storage.gp2",
    "RDS:GP3-Storage": "storage.gp3",
    "RDS:PIOPS-Storage": "storage.io1",
    "RDS:PIOPS": "iops.io1",
    "RDS:ChargedBackupUsage": "backup.storage",
}


def rds_mapper(row: dict[str, str]) -> ParsedPrice | None:
    if row.get("Deployment Option") != "Single-AZ":
        return None
    usage = usage_type(row)
    engine = row.get("Database Engine", "")
    if usage.startswith("InstanceUsage:") and row.get("Product Family") == "Database Instance":
        family = _RDS_ENGINES.get(engine)
        if family is None or row.get("License Model") != "No license required":
            return None
        # usageType abbreviates the class ("db.m5.xl"); the Instance Type column has the full name.
        instance_class = row.get("Instance Type", "")
        return price(row, "AmazonRDS", f"instance.{family}.{instance_class}", instanceClass=instance_class)
    code = _RDS_STORAGE.get(usage)
    # Storage, IOPS and backup rates are listed once per engine with identical prices.
    if code and engine == "PostgreSQL":
        return price(row, "AmazonRDS", code)
    return None


_EBS_TYPES = {"gp2", "gp3", "io1", "io2", "st1", "sc1"}


def _ec2_instance(row: dict[str, str], usage: str) -> ParsedPrice | None:
    linux_shared = (
        usage.startswith("BoxUsage:")
        and row.get("operation") == "RunInstances"
        and row.get("Operating System") == "Linux"
        and row.get("Tenancy") == "Shared"
        and row.get("Pre Installed S/W") == "NA"
        and row.get("CapacityStatus") == "Used"
        and row.get("License Model") == "No License required"
    )
    if not linux_shared:
        return None
    instance_type = row.get("Instance Type", "")
    return price(row, "AmazonEC2", f"instance.{instance_type}", instanceType=instance_type)


def _ebs_code(row: dict[str, str], usage: str, family: str) -> str | None:
    volume = row.get("Volume API Name", "")
    if volume not in _EBS_TYPES:
        return None
    if family == "Storage" and usage.startswith("EBS:VolumeUsage"):
        return f"ebs.{volume}.storage"
    if (
        family == "System Operation"
        and usage.startswith("EBS:VolumeP-IOPS")
        and volume in {"gp3", "io1", "io2"}
    ):
        return f"ebs.{volume}.iops"
    if family == "Provisioned Throughput" and usage.startswith("EBS:VolumeP-Throughput") and volume == "gp3":
        return "ebs.gp3.throughput"
    return None


def ec2_mapper(row: dict[str, str]) -> ParsedPrice | None:
    usage = usage_type(row)
    family = row.get("Product Family", "")
    if family == "Compute Instance":
        return _ec2_instance(row, usage)
    if family == "NAT Gateway" and row.get("operation") == "NatGateway":
        code = {"NatGateway-Hours": "nat.hours", "NatGateway-Bytes": "nat.bytes"}.get(usage)
        return price(row, "AmazonVPC", code) if code else None
    ebs = _ebs_code(row, usage, family)
    return price(row, "AmazonEC2", ebs) if ebs else None


#: Offer code → mapper. The order is the ingestion order (small files first).
AWS_OFFERS: dict[str, Mapper] = {
    "AWSQueueService": sqs_mapper,
    "AWSELB": elb_mapper,
    "AmazonVPC": vpc_mapper,
    "AmazonCloudWatch": cloudwatch_mapper,
    "AmazonS3": s3_mapper,
    "AWSLambda": lambda_mapper,
    "AWSDataTransfer": data_transfer_mapper,
    "AmazonRDS": rds_mapper,
    "AmazonApiGateway": apigateway_mapper,
    "AmazonSNS": sns_mapper,
    "AmazonECR": ecr_mapper,
    "AmazonECS": ecs_mapper,
    "AWSEvents": events_mapper,
    "awskms": kms_mapper,
    "AWSSecretsManager": secrets_mapper,
    "AmazonDynamoDB": dynamodb_mapper,
    "AmazonBedrockAgentCore": agentcore_mapper,
    "AmazonEC2": ec2_mapper,
}


#: SKU codes the handlers rely on, per offer. An ingest that does not produce one of them reports
#: it as ``missing`` (the rate card, if any, stays in use): this is how a region whose price file
#: is shaped differently shows up instead of silently falling back.
EXPECTED: dict[str, frozenset[tuple[str, str]]] = {
    "AWSQueueService": frozenset(
        {("AWSQueueService", "requests.standard"), ("AWSQueueService", "requests.fifo")}
    ),
    "AWSELB": frozenset({("AWSELB", c) for c in ("alb.hours", "alb.lcu", "nlb.hours", "nlb.lcu")}),
    "AmazonVPC": frozenset({("AmazonVPC", "public_ipv4.hours"), ("AmazonVPC", "endpoint.interface.hours")}),
    "AmazonCloudWatch": frozenset(
        {("AmazonCloudWatch", "logs.ingestion"), ("AmazonCloudWatch", "logs.storage")}
    ),
    "AmazonS3": frozenset(
        {
            ("AmazonS3", c)
            for c in (
                "storage.standard",
                "requests.tier1",
                "requests.tier2",
                "vectors.storage",
                "vectors.requests",
                "vectors.put.gb",
            )
        }
    ),
    "AWSLambda": frozenset({("AWSLambda", c) for c in ("requests", "compute.x86_64", "compute.arm64")}),
    "AWSDataTransfer": frozenset({("AWSDataTransfer", "internet.out"), ("AWSDataTransfer", "inter_az")}),
    "AmazonRDS": frozenset(
        {
            ("AmazonRDS", c)
            for c in (
                "instance.postgres.db.t3.micro",
                "instance.mysql.db.t3.micro",
                "storage.gp2",
                "storage.gp3",
                "backup.storage",
            )
        }
    ),
    "AmazonApiGateway": frozenset({("AmazonApiGateway", "http.requests")}),
    "AmazonSNS": frozenset({("AmazonSNS", "publish.requests")}),
    "AmazonECR": frozenset({("AmazonECR", "storage.standard")}),
    "AmazonECS": frozenset({("AmazonECS", c) for c in ("vcpu.hours", "gb.hours")}),
    "AWSEvents": frozenset({("AWSEvents", "events")}),
    "awskms": frozenset({("AWSKMS", c) for c in ("key.month", "requests")}),
    "AWSSecretsManager": frozenset({("AWSSecretsManager", c) for c in ("secret.month", "requests")}),
    "AmazonDynamoDB": frozenset(
        {("AmazonDynamoDB", c) for c in ("read_units", "write_units", "storage.standard")}
    ),
    "AmazonBedrockAgentCore": frozenset(
        {
            ("AmazonBedrockAgentCore", c)
            for c in (
                "runtime.vcpu.hours",
                "runtime.gb.hours",
                "browser.vcpu.hours",
                "browser.gb.hours",
                "code.vcpu.hours",
                "code.gb.hours",
                "gateway.invocations",
                "memory.storage.gb.month",
                "memory.ingest.gb",
                "memory.retrieve.gb",
            )
        }
    ),
    "AmazonEC2": frozenset(
        {
            ("AmazonEC2", c)
            for c in ("instance.t3.micro", "ebs.gp3.storage", "ebs.gp2.storage", "ebs.gp3.iops")
        }
        | {("AmazonVPC", "nat.hours"), ("AmazonVPC", "nat.bytes")}
    ),
}

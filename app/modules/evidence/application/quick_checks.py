"""Quick checks: instant, in-process security rules over a graph (no sandbox, nothing stored).

A full scan (checkov, trivy, tflint in the sandbox) is the source of truth, but it takes a sandbox
slot and about a minute. These rules answer "what did that change just do to my posture?" right
after every edit. Rule ids reuse checkov's where one exists, so the security agent's fixes
(``agents/application/skills/security.py`` ``FIXES``) line up with both kinds of finding.

The rules read only authored values (the exporter emits overrides, and catalog defaults stay with
Terraform), so a missing setting means the provider default, which is what checkov sees too.
"""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from app.core.errors import NotFoundError
from app.modules.evidence.application import policy
from app.modules.evidence.ports.outbound import ProposalGraphSource, VersionComponent, VersionGraph
from app.shared.authz import ActorContext
from app.shared.vocabulary import Severity

_WORLD = {"0.0.0.0/0", "::/0"}
_ADMIN_PORTS = {22: "SSH", 3389: "RDP"}


@dataclass(frozen=True, slots=True)
class QuickCheck:
    rule_id: str
    severity: Severity
    title: str
    component_id: UUID
    handle: str
    kind: str
    #: What to set to pass (a hint for the UI and the security agent, not a guarantee).
    remediation: str


@dataclass(frozen=True, slots=True)
class QuickCheckReport:
    architecture_id: UUID
    revision: int
    checks: tuple[QuickCheck, ...]


#: (rule id, severity, title, remediation)
Hit = tuple[str, Severity, str, str]
Rule = Callable[[VersionComponent, Sequence[VersionComponent]], Iterable[Hit]]


def _first(value: Any) -> Mapping[str, Any]:
    """Terraform nested blocks are one-item lists in the provider schema; accept a bare map too."""
    if isinstance(value, list) and value and isinstance(value[0], Mapping):
        return value[0]
    return value if isinstance(value, Mapping) else {}


def _true(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.lower() == "true")


def _has_child(children: Sequence[VersionComponent], *kinds: str) -> bool:
    return any(child.kind in kinds for child in children)


def _s3_bucket(component: VersionComponent, children: Sequence[VersionComponent]) -> Iterator[Hit]:
    o = component.overrides
    if not _has_child(children, "aws_s3_bucket_public_access_block"):
        yield (
            "CKV2_AWS_6",
            Severity.MEDIUM,
            "Bucket has no public access block",
            "add an S3 public access block that blocks public ACLs and policies",
        )
    versioning = _first(o.get("versioning"))
    if not _true(versioning.get("enabled")) and not _has_child(children, "aws_s3_bucket_versioning"):
        yield ("CKV_AWS_21", Severity.LOW, "Bucket versioning is off", "enable versioning")
    sse = _first(o.get("server_side_encryption_configuration"))
    has_kms = "aws:kms" in repr(sse) or _has_child(
        children, "aws_s3_bucket_server_side_encryption_configuration"
    )
    if not has_kms:
        yield (
            "CKV_AWS_145",
            Severity.LOW,
            "Bucket is not encrypted with a KMS key (S3-managed keys only)",
            "encrypt objects with KMS",
        )


def _db_instance(component: VersionComponent, _children: Sequence[VersionComponent]) -> Iterator[Hit]:
    o = component.overrides
    if _true(o.get("publicly_accessible")):
        yield (
            "CKV_AWS_17",
            Severity.HIGH,
            "Database is publicly accessible",
            "set publicly_accessible = false",
        )
    if not _true(o.get("storage_encrypted")):
        yield (
            "CKV_AWS_16",
            Severity.HIGH,
            "Database storage is not encrypted",
            "set storage_encrypted = true",
        )
    if not _true(o.get("multi_az")):
        yield ("CKV_AWS_157", Severity.MEDIUM, "Database runs in a single AZ", "set multi_az = true")
    if not _true(o.get("deletion_protection")):
        yield (
            "CKV_AWS_293",
            Severity.LOW,
            "Database has no deletion protection",
            "set deletion_protection = true",
        )


def _sqs_queue(component: VersionComponent, _children: Sequence[VersionComponent]) -> Iterator[Hit]:
    o = component.overrides
    if o.get("sqs_managed_sse_enabled") is False and not o.get("kms_master_key_id"):
        yield ("CKV_AWS_27", Severity.MEDIUM, "Queue messages are not encrypted at rest", "enable SSE")


def _lambda(component: VersionComponent, _children: Sequence[VersionComponent]) -> Iterator[Hit]:
    if _first(component.overrides.get("tracing_config")).get("mode") != "Active":
        yield (
            "CKV_AWS_50",
            Severity.LOW,
            "Function has no X-Ray tracing",
            "set tracing_config.mode = Active",
        )


def _log_group(component: VersionComponent, _children: Sequence[VersionComponent]) -> Iterator[Hit]:
    if not component.overrides.get("retention_in_days"):
        yield ("CKV_AWS_338", Severity.LOW, "Log group keeps logs forever", "set retention_in_days")


def _dynamodb(component: VersionComponent, _children: Sequence[VersionComponent]) -> Iterator[Hit]:
    if not _true(_first(component.overrides.get("point_in_time_recovery")).get("enabled")):
        yield (
            "CKV_AWS_28",
            Severity.LOW,
            "Table has no point-in-time recovery",
            "enable point_in_time_recovery",
        )


def _lb(component: VersionComponent, _children: Sequence[VersionComponent]) -> Iterator[Hit]:
    o = component.overrides
    if not _true(o.get("enable_deletion_protection")):
        yield (
            "CKV_AWS_150",
            Severity.LOW,
            "Load balancer has no deletion protection",
            "set enable_deletion_protection = true",
        )
    if o.get("load_balancer_type", "application") == "application" and not _true(
        o.get("drop_invalid_header_fields")
    ):
        yield (
            "CKV_AWS_131",
            Severity.LOW,
            "Load balancer forwards invalid HTTP headers",
            "set drop_invalid_header_fields = true",
        )


def _open_admin_ports(rules: Iterable[Mapping[str, Any]]) -> list[str]:
    exposed: list[str] = []
    for rule in rules:
        cidrs = {*(rule.get("cidr_blocks") or ()), *(rule.get("ipv6_cidr_blocks") or ())}
        single = rule.get("cidr_ipv4") or rule.get("cidr_ipv6")
        if single:
            cidrs.add(single)
        if not cidrs & _WORLD:
            continue
        low, high = rule.get("from_port"), rule.get("to_port")
        protocol = str(rule.get("protocol") or rule.get("ip_protocol") or "tcp")
        for port, name in _ADMIN_PORTS.items():
            open_all = protocol in {"-1", "all"}
            if open_all or (isinstance(low, int) and isinstance(high, int) and low <= port <= high):
                exposed.append(name)
    return sorted(set(exposed))


def _security_group(component: VersionComponent, children: Sequence[VersionComponent]) -> Iterator[Hit]:
    rules: list[Mapping[str, Any]] = [
        item for item in (component.overrides.get("ingress") or []) if isinstance(item, Mapping)
    ]
    for child in children:
        if child.kind == "aws_vpc_security_group_ingress_rule" or (
            child.kind == "aws_security_group_rule" and child.overrides.get("type") == "ingress"
        ):
            rules.append(child.overrides)
    for name in _open_admin_ports(rules):
        rule_id = "CKV_AWS_24" if name == "SSH" else "CKV_AWS_25"
        yield (
            rule_id,
            Severity.HIGH,
            f"{name} is open to the internet",
            f"restrict {name} ingress to a known CIDR or use Session Manager",
        )


RULES: dict[str, Rule] = {
    "aws_s3_bucket": _s3_bucket,
    "aws_db_instance": _db_instance,
    "aws_sqs_queue": _sqs_queue,
    "aws_lambda_function": _lambda,
    "aws_cloudwatch_log_group": _log_group,
    "aws_dynamodb_table": _dynamodb,
    "aws_lb": _lb,
    "aws_security_group": _security_group,
}

_SEVERITY_RANK = {level: index for index, level in enumerate(Severity)}


def evaluate(graph: VersionGraph) -> list[QuickCheck]:
    """Every rule over every component; ordered by severity, then component handle and rule."""
    children: dict[UUID, list[VersionComponent]] = {}
    for component in graph.components:
        for parent in {component.parent_id, component.owner_id} - {None}:
            assert parent is not None  # noqa: S101 - filtered above
            children.setdefault(parent, []).append(component)
    found: list[QuickCheck] = []
    for component in graph.components:
        rule = RULES.get(component.kind)
        if rule is None:
            continue
        for rule_id, severity, title, remediation in rule(component, children.get(component.id, [])):
            found.append(
                QuickCheck(
                    rule_id=rule_id,
                    severity=severity,
                    title=title,
                    component_id=component.id,
                    handle=component.handle,
                    kind=component.kind,
                    remediation=remediation,
                )
            )
    found.sort(key=lambda item: (_SEVERITY_RANK[item.severity], item.handle, item.rule_id))
    return found


class QuickCheckService:
    """Run the quick checks on the live head (or on the graph a proposal would produce)."""

    def __init__(self, graphs: ProposalGraphSource) -> None:
        self._graphs = graphs

    async def head(self, actor: ActorContext, architecture_id: UUID) -> QuickCheckReport:
        policy.require_read(actor)
        graph = await self._graphs.current(actor.org_id, architecture_id)
        if graph is None:
            raise NotFoundError("Architecture graph not found", code=policy.ERROR_NOT_FOUND)
        return QuickCheckReport(architecture_id, graph.graph_revision, tuple(evaluate(graph)))

    async def proposal(
        self, actor: ActorContext, architecture_id: UUID, proposal_id: UUID
    ) -> QuickCheckReport:
        policy.require_read(actor)
        preview = await self._graphs.preview(actor.org_id, proposal_id)
        if preview is None or preview.architecture_id != architecture_id:
            raise NotFoundError("Proposal not found", code=policy.ERROR_NOT_FOUND)
        return QuickCheckReport(architecture_id, preview.graph.graph_revision, tuple(evaluate(preview.graph)))


__all__ = ["RULES", "QuickCheck", "QuickCheckReport", "QuickCheckService", "evaluate"]

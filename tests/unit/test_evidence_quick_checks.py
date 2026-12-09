"""Quick checks: instant rules over the graph, aligned with checkov rule ids."""

import uuid
from typing import Any

from app.modules.evidence.application.quick_checks import evaluate
from app.modules.evidence.ports.outbound import VersionComponent, VersionGraph
from app.shared.vocabulary import Severity


def _component(kind: str, handle: str, parent: uuid.UUID | None = None, **overrides: Any) -> VersionComponent:
    return VersionComponent(
        id=uuid.uuid4(), handle=handle, name=handle, kind=kind, parent_id=parent, overrides=overrides
    )


def _graph(*components: VersionComponent) -> VersionGraph:
    return VersionGraph(
        version_id=uuid.uuid4(),
        architecture_id=uuid.uuid4(),
        graph_revision=7,
        graph_hash="",
        components=components,
        connections=(),
    )


def _rules(graph: VersionGraph, handle: str) -> set[str]:
    return {item.rule_id for item in evaluate(graph) if item.handle == handle}


def test_a_bare_bucket_flags_public_access_versioning_and_kms() -> None:
    assert _rules(_graph(_component("aws_s3_bucket", "docs")), "docs") == {
        "CKV2_AWS_6",
        "CKV_AWS_21",
        "CKV_AWS_145",
    }


def test_bucket_companions_satisfy_the_rules() -> None:
    bucket = _component("aws_s3_bucket", "docs")
    graph = _graph(
        bucket,
        _component("aws_s3_bucket_public_access_block", "docs-pab", bucket.id),
        _component("aws_s3_bucket_versioning", "docs-ver", bucket.id),
        _component("aws_s3_bucket_server_side_encryption_configuration", "docs-sse", bucket.id),
    )
    assert _rules(graph, "docs") == set()


def test_bucket_overrides_satisfy_the_rules() -> None:
    bucket = _component(
        "aws_s3_bucket",
        "docs",
        versioning=[{"enabled": True}],
        server_side_encryption_configuration=[
            {"rule": [{"apply_server_side_encryption_by_default": [{"sse_algorithm": "aws:kms"}]}]}
        ],
    )
    assert _rules(_graph(bucket), "docs") == {"CKV2_AWS_6"}


def test_a_public_unencrypted_database_is_high_severity() -> None:
    db = _component("aws_db_instance", "main", publicly_accessible=True)
    checks = [item for item in evaluate(_graph(db)) if item.handle == "main"]

    assert {item.rule_id for item in checks} == {"CKV_AWS_17", "CKV_AWS_16", "CKV_AWS_157", "CKV_AWS_293"}
    assert checks[0].severity == Severity.HIGH  # severity first


def test_a_hardened_database_passes() -> None:
    db = _component(
        "aws_db_instance",
        "main",
        publicly_accessible=False,
        storage_encrypted=True,
        multi_az=True,
        deletion_protection=True,
    )
    assert _rules(_graph(db), "main") == set()


def test_ssh_open_to_the_world_is_flagged_inline_and_as_a_rule() -> None:
    inline = _component(
        "aws_security_group",
        "web",
        ingress=[{"from_port": 22, "to_port": 22, "protocol": "tcp", "cidr_blocks": ["0.0.0.0/0"]}],
    )
    by_rule = _component("aws_security_group", "app")
    rule = _component(
        "aws_security_group_rule",
        "app-rdp",
        by_rule.id,
        type="ingress",
        from_port=3389,
        to_port=3389,
        protocol="tcp",
        cidr_blocks=["0.0.0.0/0"],
    )
    https = _component(
        "aws_security_group",
        "alb",
        ingress=[{"from_port": 443, "to_port": 443, "protocol": "tcp", "cidr_blocks": ["0.0.0.0/0"]}],
    )
    graph = _graph(inline, by_rule, rule, https)

    assert _rules(graph, "web") == {"CKV_AWS_24"}
    assert _rules(graph, "app") == {"CKV_AWS_25"}
    assert _rules(graph, "alb") == set()


def test_sqs_default_encryption_passes_but_disabled_fails() -> None:
    assert _rules(_graph(_component("aws_sqs_queue", "jobs")), "jobs") == set()
    disabled = _component("aws_sqs_queue", "jobs", sqs_managed_sse_enabled=False)
    assert _rules(_graph(disabled), "jobs") == {"CKV_AWS_27"}


def test_lambda_logs_tables_and_load_balancers() -> None:
    graph = _graph(
        _component("aws_lambda_function", "fn"),
        _component("aws_lambda_function", "traced", tracing_config=[{"mode": "Active"}]),
        _component("aws_cloudwatch_log_group", "logs"),
        _component("aws_dynamodb_table", "runs"),
        _component("aws_lb", "nlb", load_balancer_type="network", enable_deletion_protection=True),
    )
    assert _rules(graph, "fn") == {"CKV_AWS_50"}
    assert _rules(graph, "traced") == set()
    assert _rules(graph, "logs") == {"CKV_AWS_338"}
    assert _rules(graph, "runs") == {"CKV_AWS_28"}
    assert _rules(graph, "nlb") == set()


def test_unknown_kinds_are_ignored() -> None:
    assert evaluate(_graph(_component("aws_vpc", "main"))) == []

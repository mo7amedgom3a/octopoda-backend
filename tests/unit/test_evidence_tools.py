"""Trivy/TFLint/OPA normalizers and their optional commands."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.modules.evidence.application.normalizers import opa, tflint, trivy
from app.modules.evidence.application.normalizers.base import (
    MalformedToolOutputError,
    RunContext,
)
from app.modules.evidence.application.scan import build_commands
from app.modules.evidence.application.targets import SourceMap
from app.modules.evidence.domain.value_objects import TargetType
from app.shared.vocabulary import Severity

ARCH = uuid4()
VERSION = uuid4()
RUN = uuid4()
COMPONENT = uuid4()


def context() -> RunContext:
    return RunContext(
        org_id=uuid4(),
        architecture_id=ARCH,
        version_id=VERSION,
        run_id=RUN,
        observed_at=datetime(2026, 11, 30, tzinfo=UTC),
        source_version="test",
    )


def source_map() -> SourceMap:
    return SourceMap(by_address={"aws_s3_bucket.invoices": COMPONENT}, by_source_address={})


def test_trivy_maps_resource_and_drops_code() -> None:
    payload = {
        "Results": [
            {
                "Target": "storage.tf",
                "Type": "terraform",
                "Misconfigurations": [
                    {
                        "ID": "AVD-AWS-0088",
                        "AVDID": "AVD-AWS-0088",
                        "Title": "Bucket does not encrypt",
                        "Description": "Missing encryption",
                        "Severity": "HIGH",
                        "Status": "FAIL",
                        "Resolution": "Enable encryption",
                        "CauseMetadata": {
                            "Resource": "aws_s3_bucket.invoices",
                            "StartLine": 4,
                            "Code": {"Lines": [{"Content": "password = 'hunter2'"}]},
                        },
                    },
                    {
                        "ID": "AVD-AWS-0000",
                        "Title": "Passed",
                        "Severity": "LOW",
                        "Status": "PASS",
                        "CauseMetadata": {"Resource": "aws_s3_bucket.invoices"},
                    },
                    {
                        "ID": "AVD-AWS-9999",
                        "Title": "Unknown resource",
                        "Severity": "UNKNOWN",
                        "Status": "FAIL",
                        "CauseMetadata": {"Resource": "aws_instance.other", "StartLine": 9},
                    },
                ],
            }
        ]
    }
    result = trivy.normalize(payload, context=context(), source_map=source_map())

    assert len(result.findings) == 2
    first = result.findings[0]
    assert first.component_id == COMPONENT
    assert first.severity is Severity.HIGH
    assert first.file == "storage.tf"
    assert first.line == 4
    assert "hunter2" not in str(first.payload)
    assert "Code" not in first.payload
    assert result.findings[1].component_id is None
    assert result.findings[1].severity is Severity.INFO
    assert result.stats["unmapped"] == 1


def test_tflint_maps_severity_and_drops_callers() -> None:
    payload = {
        "issues": [
            {
                "rule": {
                    "name": "aws_instance_invalid_type",
                    "severity": "error",
                    "link": "https://example.invalid/rule",
                },
                "message": "invalid instance type",
                "range": {"filename": "compute.tf", "start": {"line": 12, "column": 1}},
                "callers": [{"code": "password = 'hunter2'"}],
            },
            {
                "rule": {"name": "terraform_unused_declarations", "severity": "notice"},
                "message": "unused",
                "range": {"filename": "variables.tf", "start": {"line": 2}},
            },
        ]
    }
    result = tflint.normalize(payload, context=context(), source_map=source_map())

    assert [finding.severity for finding in result.findings] == [Severity.HIGH, Severity.LOW]
    assert all(finding.component_id is None for finding in result.findings)
    assert "hunter2" not in str(result.findings[0].payload)
    assert "callers" not in result.findings[0].payload


def test_opa_maps_metadata_and_target() -> None:
    payload = [
        {
            "filename": "storage.tf",
            "namespace": "octopoda.security",
            "successes": 3,
            "failures": [
                {
                    "msg": "S3 buckets must be encrypted",
                    "metadata": {
                        "rule": "OCTO_S3_01",
                        "severity": "high",
                        "resource": "aws_s3_bucket.invoices",
                        "line": 7,
                    },
                }
            ],
        }
    ]
    result = opa.normalize(payload, context=context(), source_map=source_map())

    assert len(result.findings) == 1
    finding = result.findings[0]
    assert finding.rule_id == "OCTO_S3_01"
    assert finding.severity is Severity.HIGH
    assert finding.component_id == COMPONENT
    assert finding.line == 7
    assert finding.payload["policy"] == "octopoda.security"
    assert any(target.target_type is TargetType.COMPONENT for target in result.evidence[0].targets)


def test_malformed_tool_output_raises() -> None:
    for normalize in (trivy.normalize, tflint.normalize, opa.normalize):
        with pytest.raises(MalformedToolOutputError):
            normalize("not json", context=context(), source_map=source_map())


def test_optional_tool_commands_and_opa_policy_gate() -> None:
    commands = build_commands(backend="execution", fmt_timeout=10, checkov_timeout=20, opa_policy_dir=None)
    ids = {command.id for command in commands}
    assert {"checkov", "trivy", "tflint"} <= ids
    assert "opa" not in ids

    with_policy = build_commands(
        backend="execution",
        fmt_timeout=10,
        checkov_timeout=20,
        opa_policy_dir="/opt/octopoda/policies",
    )
    assert "opa" in {command.id for command in with_policy}
    tflint_command = next(command for command in with_policy if command.id == "tflint")
    assert any(item.startswith("TFLINT_PLUGIN_DIR=") for item in tflint_command.env)

"""Checkov normalizer: mapping, severity, fingerprints, payload safety and determinism."""

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.modules.evidence.application.normalizers import checkov
from app.modules.evidence.application.normalizers.base import (
    MalformedToolOutputError,
    RunContext,
)
from app.modules.evidence.application.targets import SourceMap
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
        source_version="3.2.100",
    )


def source_map() -> SourceMap:
    return SourceMap(
        by_address={"aws_s3_bucket.invoices": COMPONENT},
        by_source_address={},
    )


def report(*checks: dict) -> dict:
    return {"results": {"failed_checks": list(checks)}, "summary": {"failed": len(checks)}}


def mapped_check(**overrides: object) -> dict:
    check = {
        "check_id": "CKV_AWS_145",
        "check_name": "Ensure S3 bucket is encrypted",
        "severity": "HIGH",
        "resource": "aws_s3_bucket.invoices",
        "file_path": "storage.tf",
        "file_line_range": [4, 12],
        "check_type": "terraform",
        "guideline": "https://example.invalid/CKV_AWS_145",
        "code_block": [{"line": "password = 'hunter2'"}],
        "evaluations": {"password": "hunter2"},
    }
    check.update(overrides)
    return check


def test_maps_address_to_component_and_strips_raw_values() -> None:
    result = checkov.normalize(report(mapped_check()), context=context(), source_map=source_map())

    assert len(result.findings) == 1
    finding = result.findings[0]
    assert finding.component_id == COMPONENT
    assert finding.severity is Severity.HIGH
    assert finding.file == "storage.tf"
    assert finding.line == 4
    assert finding.payload["componentId"] == str(COMPONENT)
    # Neither Checkov's code block nor its evaluations may reach evidence.
    assert "code_block" not in finding.payload
    assert "evaluations" not in finding.payload
    assert "hunter2" not in json.dumps(finding.payload)


def test_unmapped_and_missing_severity_are_kept_visible() -> None:
    check = mapped_check(
        check_id="CKV_AWS_999",
        resource="aws_instance.unknown",
        severity=None,
        file_path=None,
    )
    result = checkov.normalize(report(check), context=context(), source_map=source_map())

    assert len(result.findings) == 1
    finding = result.findings[0]
    assert finding.component_id is None
    assert finding.severity is Severity.MEDIUM
    assert result.stats["unmapped"] == 1
    assert any("not in this version" for warning in result.warnings)
    assert any("missing severity" in warning for warning in result.warnings)


def test_unknown_severity_maps_to_info() -> None:
    result = checkov.normalize(
        report(mapped_check(severity="NOT_A_SEVERITY")), context=context(), source_map=source_map()
    )
    assert result.findings[0].severity is Severity.INFO


def test_duplicate_lines_dedupe_with_a_count() -> None:
    result = checkov.normalize(
        report(mapped_check(), mapped_check()), context=context(), source_map=source_map()
    )
    assert len(result.findings) == 1
    assert result.stats["duplicates"] == 1


def test_normalization_is_deterministic() -> None:
    first = checkov.normalize(
        report(mapped_check(), mapped_check(check_id="CKV_AWS_999", resource="aws_x.y")),
        context=context(),
        source_map=source_map(),
    )
    second = checkov.normalize(
        report(mapped_check(), mapped_check(check_id="CKV_AWS_999", resource="aws_x.y")),
        context=context(),
        source_map=source_map(),
    )
    assert [(item.fingerprint, item.evidence_key) for item in first.findings] == [
        (item.fingerprint, item.evidence_key) for item in second.findings
    ]
    assert [item.idempotency_key for item in first.evidence] == [
        item.idempotency_key for item in second.evidence
    ]


def test_malformed_output_raises() -> None:
    with pytest.raises(MalformedToolOutputError):
        checkov.normalize("not json", context=context(), source_map=source_map())
    with pytest.raises(MalformedToolOutputError):
        checkov.normalize({"results": []}, context=context(), source_map=source_map())

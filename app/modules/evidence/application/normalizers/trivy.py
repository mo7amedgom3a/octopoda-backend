"""Trivy config JSON → normalized findings.

Input: ``trivy config . --format json --quiet``. Only failed misconfigurations are normalized.
``CauseMetadata.Code`` is deliberately dropped (it contains source values); the resource address,
line range and remediation text are kept.
"""

import json
from typing import Any

from app.modules.evidence.application.normalizers.base import (
    MalformedToolOutputError,
    NormalizedResult,
    RunContext,
)
from app.modules.evidence.application.normalizers.common import draft_finding
from app.modules.evidence.application.targets import SourceMap
from app.modules.evidence.domain.value_objects import Tool
from app.shared.vocabulary import Severity

_SEVERITIES = {
    "CRITICAL": Severity.CRITICAL,
    "HIGH": Severity.HIGH,
    "MEDIUM": Severity.MEDIUM,
    "LOW": Severity.LOW,
    "UNKNOWN": Severity.INFO,
}
DEFAULT_SEVERITY = Severity.MEDIUM


def _document(raw: str | bytes | dict[str, Any]) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as exc:
        raise MalformedToolOutputError("trivy output is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise MalformedToolOutputError("trivy output is not a JSON object")
    return parsed


def _severity(value: Any) -> Severity:
    if isinstance(value, str):
        return _SEVERITIES.get(value.strip().upper(), Severity.INFO)
    return DEFAULT_SEVERITY


def _line(cause: dict[str, Any]) -> int | None:
    value = cause.get("StartLine")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def normalize(
    raw: str | bytes | dict[str, Any],
    *,
    context: RunContext,
    source_map: SourceMap,
) -> NormalizedResult:
    document = _document(raw)
    results = document.get("Results")
    if results is None:
        results = []
    if not isinstance(results, list):
        raise MalformedToolOutputError("trivy 'Results' is not a list")

    warnings: list[str] = []
    findings = []
    evidence = []
    seen: set[str] = set()
    duplicates = 0
    total_misconfigurations = 0

    for result in results:
        if not isinstance(result, dict):
            warnings.append("skipped a non-object trivy result")
            continue
        target = result.get("Target") if isinstance(result.get("Target"), str) else None
        file = target if target not in {None, ".", ""} else None
        misconfigurations = result.get("Misconfigurations")
        if misconfigurations is None:
            continue
        if not isinstance(misconfigurations, list):
            raise MalformedToolOutputError("trivy 'Misconfigurations' is not a list")
        for item in misconfigurations:
            if not isinstance(item, dict):
                warnings.append("skipped a non-object misconfiguration")
                continue
            total_misconfigurations += 1
            status = item.get("Status")
            if isinstance(status, str) and status.upper() != "FAIL":
                continue
            rule_id = item.get("ID") or item.get("AVDID")
            if not isinstance(rule_id, str) or not rule_id:
                warnings.append("skipped a misconfiguration without an id")
                continue
            cause = item.get("CauseMetadata")
            cause = cause if isinstance(cause, dict) else {}
            address = cause.get("Resource") if isinstance(cause.get("Resource"), str) else None
            title = item.get("Title") if isinstance(item.get("Title"), str) else rule_id
            message = item.get("Message") or item.get("Description") or title
            finding, draft = draft_finding(
                context=context,
                source_map=source_map,
                tool=Tool.TRIVY,
                rule_id=rule_id,
                severity=_severity(item.get("Severity")),
                title=str(title),
                message=str(message),
                address=address,
                file=file,
                line=_line(cause),
                extra={
                    "avdId": item.get("AVDID") if isinstance(item.get("AVDID"), str) else None,
                    "resource": address,
                    "checkType": result.get("Type") if isinstance(result.get("Type"), str) else None,
                    "resolution": (
                        item.get("Resolution") if isinstance(item.get("Resolution"), str) else None
                    ),
                },
            )
            if finding.fingerprint in seen:
                duplicates += 1
                continue
            seen.add(finding.fingerprint)
            findings.append(finding)
            evidence.append(draft)

    ordered = tuple(
        sorted(
            findings,
            key=lambda item: (
                item.rule_id,
                str(item.component_id or ""),
                item.file or "",
                item.line or 0,
            ),
        )
    )
    mapped = sum(1 for item in ordered if item.component_id is not None)
    return NormalizedResult(
        findings=ordered,
        evidence=tuple(evidence),
        warnings=tuple(dict.fromkeys(warnings)),
        stats={
            "failed": total_misconfigurations,
            "mapped": mapped,
            "unmapped": len(ordered) - mapped,
            "duplicates": duplicates,
        },
    )


__all__ = ["normalize"]

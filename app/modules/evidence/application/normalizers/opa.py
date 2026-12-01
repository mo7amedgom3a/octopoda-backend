"""OPA / conftest JSON → normalized findings.

Input: ``conftest test --output json --policy <dir>``. Policies are optional in the scan image: a
missing policy directory means the step is skipped, not a failed run. A failure's rule/severity
come from its metadata (``rule``/``id``, ``severity``) with safe defaults; policy source is never
stored.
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
    "INFO": Severity.INFO,
}
_DECISIONS = {"DENY": Severity.HIGH, "WARN": Severity.MEDIUM}


def _document(raw: str | bytes | dict[str, Any] | list[Any]) -> list[Any]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        results = raw.get("results")
        if isinstance(results, list):
            return list(results)
        raise MalformedToolOutputError("conftest output has no results list")
    try:
        parsed = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as exc:
        raise MalformedToolOutputError("conftest output is not valid JSON") from exc
    if isinstance(parsed, list):
        return list(parsed)
    if isinstance(parsed, dict):
        results = parsed.get("results")
        if isinstance(results, list):
            return list(results)
    raise MalformedToolOutputError("conftest output is not a result list")


def _severity(metadata: dict[str, Any]) -> Severity:
    value = metadata.get("severity") or metadata.get("level") or metadata.get("decision")
    if isinstance(value, str):
        key = value.strip().upper()
        if key in _SEVERITIES:
            return _SEVERITIES[key]
        if key in _DECISIONS:
            return _DECISIONS[key]
    return Severity.MEDIUM


def _line(metadata: dict[str, Any]) -> int | None:
    value = metadata.get("line")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def normalize(
    raw: str | bytes | dict[str, Any] | list[Any],
    *,
    context: RunContext,
    source_map: SourceMap,
) -> NormalizedResult:
    results = _document(raw)
    warnings: list[str] = []
    findings = []
    evidence = []
    seen: set[str] = set()
    duplicates = 0
    total_failures = 0
    total_successes = 0

    for result in results:
        if not isinstance(result, dict):
            warnings.append("skipped a non-object conftest result")
            continue
        filename = result.get("filename") if isinstance(result.get("filename"), str) else None
        namespace = result.get("namespace") if isinstance(result.get("namespace"), str) else None
        successes = result.get("successes")
        if isinstance(successes, int):
            total_successes += successes
        failures = result.get("failures") or []
        if not isinstance(failures, list):
            warnings.append("skipped a conftest result with non-list failures")
            continue
        for failure in failures:
            if not isinstance(failure, dict):
                warnings.append("skipped a non-object conftest failure")
                continue
            total_failures += 1
            metadata = failure.get("metadata")
            metadata = metadata if isinstance(metadata, dict) else {}
            rule_id = metadata.get("rule") or metadata.get("id") or namespace or "opa"
            message = failure.get("msg") or "policy denied"
            title = metadata.get("title") or str(rule_id)
            address = metadata.get("resource") or metadata.get("address")
            finding, draft = draft_finding(
                context=context,
                source_map=source_map,
                tool=Tool.OPA,
                rule_id=str(rule_id),
                severity=_severity(metadata),
                title=str(title),
                message=str(message),
                address=address if isinstance(address, str) else None,
                file=filename,
                line=_line(metadata),
                extra={
                    "policy": namespace,
                    "decision": (
                        metadata.get("decision") if isinstance(metadata.get("decision"), str) else None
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
            "failed": total_failures,
            "passed": total_successes,
            "mapped": mapped,
            "unmapped": len(ordered) - mapped,
            "duplicates": duplicates,
        },
    )


__all__ = ["normalize"]

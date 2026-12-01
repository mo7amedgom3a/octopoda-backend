"""Checkov JSON → normalized findings.

Input is Checkov's ``--output json`` document (all frameworks or Terraform only). The parser is
deliberately conservative:

- only ``results.failed_checks`` produces findings;
- unknown severities map to ``medium`` (missing) or ``info`` (unexpected value), with a warning;
- a finding that cannot be pinned to a component stays architecture-level;
- only an allowlist of fields reaches evidence — never ``code_block`` or ``evaluations``, which can
  contain resource values.
"""

import json
from typing import Any

from app.modules.evidence.application.normalizers.base import (
    NORMALIZER_VERSION,
    EvidenceDraft,
    FindingDraft,
    MalformedToolOutputError,
    NormalizedResult,
    RunContext,
    TargetRef,
    canonical_key,
    digest,
)
from app.modules.evidence.application.targets import SourceMap
from app.modules.evidence.domain.value_objects import EvidenceType, TargetType, Tool
from app.shared.vocabulary import Severity

_SEVERITIES = {
    "CRITICAL": Severity.CRITICAL,
    "HIGH": Severity.HIGH,
    "MEDIUM": Severity.MEDIUM,
    "LOW": Severity.LOW,
    "INFO": Severity.INFO,
    "INFORMATIONAL": Severity.INFO,
    "UNKNOWN": Severity.INFO,
}


def _document(raw: str | bytes | dict[str, Any]) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as exc:
        raise MalformedToolOutputError("checkov output is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise MalformedToolOutputError("checkov output is not a JSON object")
    return parsed


def _severity(value: Any) -> tuple[Severity, str | None]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return Severity.MEDIUM, "missing severity; normalized to medium"
    key = str(value).strip().upper()
    normalized = _SEVERITIES.get(key)
    if normalized is None:
        return Severity.INFO, f"unknown severity {value!r}; normalized to info"
    return normalized, None


def _line(value: Any) -> int | None:
    if isinstance(value, list) and value and isinstance(value[0], int):
        return value[0]
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _file(value: Any) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _frameworks(value: Any) -> tuple[str, ...]:
    if isinstance(value, list):
        return tuple(str(item) for item in value if isinstance(item, str) and item)
    return ()


def normalize(  # noqa: PLR0915 - one linear pass per tool record
    raw: str | bytes | dict[str, Any],
    *,
    context: RunContext,
    source_map: SourceMap,
) -> NormalizedResult:
    document = _document(raw)
    results = document.get("results")
    if not isinstance(results, dict):
        raise MalformedToolOutputError("checkov output has no 'results' object")
    failed = results.get("failed_checks")
    if failed is None:
        failed = []
    if not isinstance(failed, list):
        raise MalformedToolOutputError("checkov 'results.failed_checks' is not a list")

    warnings: list[str] = []
    drafts: dict[str, FindingDraft] = {}
    evidence: list[EvidenceDraft] = []
    duplicates = 0

    for entry in failed:
        if not isinstance(entry, dict):
            warnings.append("skipped a non-object failed check")
            continue
        rule_id = entry.get("check_id")
        if not isinstance(rule_id, str) or not rule_id:
            warnings.append("skipped a failed check without a check_id")
            continue
        address = entry.get("resource") if isinstance(entry.get("resource"), str) else None
        component_id = source_map.component_for(address)
        if address and component_id is None:
            warnings.append(f"{rule_id}: {address} is not in this version; kept architecture-level")
        severity, severity_warning = _severity(entry.get("severity"))
        if severity_warning:
            warnings.append(f"{rule_id}: {severity_warning}")

        file = _file(entry.get("file_path"))
        line = _line(entry.get("file_line_range"))
        raw_title = entry.get("check_name")
        title = raw_title if isinstance(raw_title, str) and raw_title else rule_id
        message = raw_title if isinstance(raw_title, str) else title
        check_type = entry.get("check_type")
        guideline = entry.get("guideline")
        frameworks = _frameworks(entry.get("frameworks"))
        subject_type = TargetType.COMPONENT if component_id is not None else TargetType.ARCHITECTURE
        subject_id = component_id if component_id is not None else context.architecture_id
        fingerprint = digest(f"checkov:{rule_id}:{subject_type.value}:{subject_id}:{file or ''}:{line or ''}")
        payload: dict[str, Any] = {
            "ruleId": rule_id,
            "tool": Tool.CHECKOV.value,
            "severity": severity.value,
            "title": title,
            "message": message,
            "componentId": str(component_id) if component_id is not None else None,
            "file": file,
            "line": line,
            "checkType": check_type if isinstance(check_type, str) else None,
            "guideline": guideline if isinstance(guideline, str) else None,
            "frameworks": list(frameworks),
            "sourceVersion": context.source_version,
            "normalizerVersion": NORMALIZER_VERSION,
        }
        key = canonical_key(
            {
                "tool": Tool.CHECKOV.value,
                "ruleId": rule_id,
                "severity": severity.value,
                "title": title,
                "message": message,
                "componentId": payload["componentId"],
                "file": file,
                "line": line,
                "sourceVersion": context.source_version,
                "normalizerVersion": NORMALIZER_VERSION,
            }
        )
        targets = [
            TargetRef(TargetType.ARCHITECTURE, context.architecture_id),
        ]
        if context.version_id is not None:
            targets.append(TargetRef(TargetType.VERSION, context.version_id))
        if component_id is not None:
            targets.append(TargetRef(TargetType.COMPONENT, component_id))
        draft = FindingDraft(
            rule_id=rule_id,
            tool=Tool.CHECKOV,
            severity=severity,
            title=title,
            message=message,
            component_id=component_id,
            connection_id=None,
            file=file,
            line=line,
            frameworks=frameworks,
            fingerprint=fingerprint,
            payload=payload,
            evidence_key=key,
        )
        if fingerprint in drafts:
            duplicates += 1
            continue
        drafts[fingerprint] = draft
        evidence.append(
            EvidenceDraft(
                type=EvidenceType.FINDING,
                source=Tool.CHECKOV.value,
                source_version=context.source_version,
                idempotency_key=key,
                payload=payload,
                targets=tuple(targets),
            )
        )

    ordered = tuple(
        sorted(
            drafts.values(),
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
            "failed": len(failed),
            "mapped": mapped,
            "unmapped": len(ordered) - mapped,
            "duplicates": duplicates,
        },
    )


__all__ = ["normalize"]

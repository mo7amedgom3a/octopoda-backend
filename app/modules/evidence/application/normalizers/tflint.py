"""TFLint JSON → normalized findings.

Input: ``tflint --format json``. TFLint has no resource address in its output, so findings are
architecture-level unless a future source map resolves the file/line; the file and line are still
stored. ``callers`` is dropped (it can contain source snippets).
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
    "ERROR": Severity.HIGH,
    "WARNING": Severity.MEDIUM,
    "NOTICE": Severity.LOW,
    "INFO": Severity.INFO,
}


def _document(raw: str | bytes | dict[str, Any] | list[Any]) -> dict[str, Any]:
    if isinstance(raw, list):
        return {"issues": raw}
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as exc:
        raise MalformedToolOutputError("tflint output is not valid JSON") from exc
    if isinstance(parsed, list):
        return {"issues": parsed}
    if not isinstance(parsed, dict):
        raise MalformedToolOutputError("tflint output is not a JSON object")
    return parsed


def _severity(value: Any) -> Severity:
    if isinstance(value, str):
        return _SEVERITIES.get(value.strip().upper(), Severity.MEDIUM)
    return Severity.MEDIUM


def _range(issue: dict[str, Any]) -> tuple[str | None, int | None]:
    value = issue.get("range")
    if not isinstance(value, dict):
        return None, None
    filename = value.get("filename") if isinstance(value.get("filename"), str) else None
    start = value.get("start")
    line = None
    if isinstance(start, dict) and isinstance(start.get("line"), int):
        line = start["line"]
    return filename, line


def normalize(
    raw: str | bytes | dict[str, Any] | list[Any],
    *,
    context: RunContext,
    source_map: SourceMap,
) -> NormalizedResult:
    document = _document(raw)
    issues = document.get("issues")
    if issues is None:
        issues = []
    if not isinstance(issues, list):
        raise MalformedToolOutputError("tflint 'issues' is not a list")

    warnings: list[str] = []
    findings = []
    evidence = []
    seen: set[str] = set()
    duplicates = 0

    for issue in issues:
        if not isinstance(issue, dict):
            warnings.append("skipped a non-object tflint issue")
            continue
        rule = issue.get("rule")
        rule = rule if isinstance(rule, dict) else {}
        rule_id = rule.get("name") or rule.get("id")
        if not isinstance(rule_id, str) or not rule_id:
            warnings.append("skipped a tflint issue without a rule name")
            continue
        file, line = _range(issue)
        raw_message = issue.get("message")
        message = raw_message if isinstance(raw_message, str) else rule_id
        title = rule_id.replace("_", " ")
        finding, draft = draft_finding(
            context=context,
            source_map=source_map,
            tool=Tool.TFLINT,
            rule_id=rule_id,
            severity=_severity(rule.get("severity")),
            title=title,
            message=message,
            file=file,
            line=line,
            extra={
                "link": rule.get("link") if isinstance(rule.get("link"), str) else None,
                "checkType": "terraform",
            },
        )
        if finding.fingerprint in seen:
            duplicates += 1
            continue
        seen.add(finding.fingerprint)
        findings.append(finding)
        evidence.append(draft)

    if document.get("errors"):
        warnings.append(f"tflint reported {len(document['errors'])} parser error(s)")

    ordered = tuple(sorted(findings, key=lambda item: (item.rule_id, item.file or "", item.line or 0)))
    unmapped = sum(1 for item in ordered if item.component_id is None)
    return NormalizedResult(
        findings=ordered,
        evidence=tuple(evidence),
        warnings=tuple(dict.fromkeys(warnings)),
        stats={
            "failed": len(issues),
            "mapped": len(ordered) - unmapped,
            "unmapped": unmapped,
            "duplicates": duplicates,
        },
    )


__all__ = ["normalize"]

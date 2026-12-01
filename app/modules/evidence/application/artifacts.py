"""Sanitize raw tool output before it is stored as an artifact.

Normalized evidence is already an allowlist, but raw scanner JSON can carry source snippets,
evaluated attribute values or secrets. These functions reduce each tool's document to the fields
that are safe to keep for debugging/audit; the artifact store never sees the original bytes.
"""

import json
from typing import Any

from app.modules.evidence.domain.value_objects import Tool

_CHECKOV_KEYS = (
    "check_id",
    "check_name",
    "severity",
    "resource",
    "file_path",
    "file_line_range",
    "check_type",
    "guideline",
)
_TRIVY_DROP = {"code", "Code", "evaluations", "code_block"}


def _drop_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _drop_keys(item) for key, item in value.items() if key not in _TRIVY_DROP}
    if isinstance(value, list):
        return [_drop_keys(item) for item in value]
    return value


def _checkov(document: dict[str, Any]) -> dict[str, Any]:
    failed = document.get("results", {}).get("failed_checks", [])
    return {
        "results": {
            "failed_checks": [
                {key: item.get(key) for key in _CHECKOV_KEYS if key in item}
                for item in failed
                if isinstance(item, dict)
            ]
        }
    }


def _tflint(document: dict[str, Any]) -> dict[str, Any]:
    issues = []
    for issue in document.get("issues", []):
        if not isinstance(issue, dict):
            continue
        issues.append({key: value for key, value in issue.items() if key != "callers"})
    return {"issues": issues, "errors": document.get("errors", [])}


def _opa(document: Any) -> Any:
    results = document if isinstance(document, list) else document.get("results", [])
    safe = []
    for result in results:
        if not isinstance(result, dict):
            continue
        failures = []
        for failure in result.get("failures", []) or []:
            if not isinstance(failure, dict):
                continue
            metadata = failure.get("metadata")
            metadata = metadata if isinstance(metadata, dict) else {}
            failures.append(
                {
                    "msg": failure.get("msg"),
                    "metadata": {
                        key: metadata.get(key)
                        for key in ("rule", "id", "title", "severity", "resource", "address", "line")
                        if key in metadata
                    },
                }
            )
        safe.append(
            {
                "filename": result.get("filename"),
                "namespace": result.get("namespace"),
                "failures": failures,
                "successes": result.get("successes", 0),
            }
        )
    return safe


def sanitize(tool: Tool, raw: str | bytes) -> bytes:
    """Parse the tool document, strip unsafe fields and return canonical compact JSON."""
    try:
        document = json.loads(raw)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{tool.value} output is not JSON") from exc
    if tool is Tool.CHECKOV and isinstance(document, dict):
        cleaned = _checkov(document)
    elif tool is Tool.TRIVY:
        cleaned = _drop_keys(document)
    elif tool is Tool.TFLINT and isinstance(document, dict):
        cleaned = _tflint(document)
    elif tool is Tool.OPA:
        cleaned = _opa(document)
    else:
        cleaned = document
    return json.dumps(cleaned, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


__all__ = ["sanitize"]

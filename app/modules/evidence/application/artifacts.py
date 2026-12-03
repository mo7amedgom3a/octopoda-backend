"""Sanitize raw tool output before it is stored as an artifact.

Normalized evidence is already an allowlist, but raw scanner JSON can carry source snippets,
evaluated attribute values or secrets. These functions reduce each tool's document to the fields
that are safe to keep for debugging/audit; the artifact store never sees the original bytes.
"""

import json
import re
import shlex
from collections.abc import Mapping, Sequence
from typing import Any

from app.modules.evidence.domain.value_objects import Tool
from app.modules.evidence.ports.outbound import CommandResult, SandboxCommand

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


#: The whole replay log, and each command's stdout/stderr inside it.
TERMINAL_LOG_MAX_BYTES = 256 * 1024
TERMINAL_STREAM_MAX_CHARS = 32 * 1024
TERMINAL_LOG_NAME = "terminal.log"

#: Commands whose stdout is a raw tool document (it can carry source snippets and evaluated
#: values): the log keeps a one-line note instead, and the sanitized JSON is its own artifact.
_DOCUMENT_COMMANDS = {"checkov", "checkov_filter", "trivy", "tflint", "opa"}

_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{16}\b"), "[redacted-access-key]"),
    (
        re.compile(
            r"(?i)\b(aws_secret_access_key|aws_session_token|secret|password|passwd|token|api[_-]?key)"
            r"(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"
        ),
        r"\1\2[redacted]",
    ),
    (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
        "[redacted-key]",
    ),
    (re.compile(r"(?<![\d.])\d{12}(?![\d.])"), "[account]"),
)


def redact_text(text: str) -> str:
    """Best-effort scrub of credentials and account ids from free-form tool output."""
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


def _is_document(text: str) -> bool:
    """Whole-output JSON (a tool report, whatever the command): summarised, never copied."""
    stripped = text.strip()
    if not stripped or stripped[0] not in "[{":
        return False
    try:
        json.loads(stripped)
    except ValueError:
        return False
    return True


def _clip(text: str) -> str:
    if len(text) <= TERMINAL_STREAM_MAX_CHARS:
        return text
    dropped = len(text) - TERMINAL_STREAM_MAX_CHARS
    return f"{text[:TERMINAL_STREAM_MAX_CHARS]}\n[... {dropped} more characters not kept]\n"


_KIB = 1024


def _size(count: int) -> str:
    return f"{count} B" if count < _KIB else f"{count / _KIB:.1f} KB"


def terminal_log(
    commands: Sequence[SandboxCommand],
    results: Sequence[CommandResult],
    *,
    notes: Mapping[str, str] | None = None,
    error: str | None = None,
    kept: str = "kept as a sanitized artifact",
) -> bytes:
    """The scan's shell session as plain text, for replay after the sandbox is gone.

    Each command prints as `$ argv`, then its (redacted, clipped) output, then `[exit N · 1.2s]`.
    Tool documents are summarised (`notes` adds e.g. "3 findings"; `kept` says where the document
    went: a scan stores it as an artifact, an agent's check parses it into its result). Capped at
    TERMINAL_LOG_MAX_BYTES so a huge run never makes a huge artifact.
    """
    by_id = {result.id: result for result in results}
    notes = notes or {}
    parts: list[str] = []
    for command in commands:
        result = by_id.get(command.id)
        parts.append(f"$ {shlex.join(command.argv)}\n")
        if result is None:
            parts.append("[not run]\n\n")
            continue
        if command.id in _DOCUMENT_COMMANDS or _is_document(result.stdout):
            if result.stdout:
                note = notes.get(command.id) or notes.get(f"{command.id}_filter")
                summary = f"[{_size(len(result.stdout.encode()))} of JSON output {kept}"
                parts.append(f"{summary}{f' · {note}' if note else ''}]\n")
        elif result.stdout:
            parts.append(_clip(result.stdout))
        if result.stderr:
            parts.append(_clip(result.stderr))
        if parts[-1] and not parts[-1].endswith("\n"):
            parts.append("\n")
        status = "timed out" if result.timed_out else f"exit {result.exit_code}"
        parts.append(f"[{status} · {result.duration_ms / 1000:.1f}s]\n\n")
    if error:
        parts.append(f"[sandbox error] {error}\n")
    data = redact_text("".join(parts)).encode("utf-8")
    if len(data) > TERMINAL_LOG_MAX_BYTES:
        marker = b"\n[log truncated]\n"
        data = data[: TERMINAL_LOG_MAX_BYTES - len(marker)].decode("utf-8", "ignore").encode() + marker
    return data


__all__ = ["TERMINAL_LOG_MAX_BYTES", "TERMINAL_LOG_NAME", "redact_text", "sanitize", "terminal_log"]

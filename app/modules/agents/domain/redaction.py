"""Redaction and truncation for anything stored in a transcript or tool-call record (pure).

Secrets, AWS access keys, 12-digit account ids and ARNs' account segments are masked before a
tool argument/result or message is persisted or streamed. Values under secret-looking keys are
dropped entirely.
"""

from __future__ import annotations

import json
import re
from typing import Any

MASK = "***"
MAX_DEPTH = 8
_SECRET_KEY = re.compile(r"(password|secret|token|private[_-]?key|access[_-]?key|credential)", re.IGNORECASE)
_ACCESS_KEY = re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{16}\b")
_ACCOUNT_ID = re.compile(r"(?<![\d.])\d{12}(?![\d.])")
_ARN_ACCOUNT = re.compile(r"(arn:aws[a-z-]*:[a-z0-9-]*:[a-z0-9-]*:)(\d{12})")


def redact_text(value: str) -> str:
    value = _ARN_ACCOUNT.sub(lambda match: f"{match.group(1)}{MASK}", value)
    value = _ACCESS_KEY.sub(MASK, value)
    return _ACCOUNT_ID.sub(MASK, value)


def redact(value: Any, *, depth: int = 0) -> Any:
    """Deep copy with secrets masked (bounded depth; deeper values are summarized)."""
    if depth > MAX_DEPTH:
        return "…"
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {
            str(key): (MASK if _SECRET_KEY.search(str(key)) else redact(item, depth=depth + 1))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(item, depth=depth + 1) for item in value]
    return value


def truncate(value: Any, *, max_bytes: int) -> Any:
    """``value`` if its JSON fits ``max_bytes``; otherwise a ``{truncated, preview}`` marker."""
    encoded = json.dumps(value, default=str, ensure_ascii=False)
    if len(encoded.encode()) <= max_bytes:
        return value
    return {"truncated": True, "bytes": len(encoded.encode()), "preview": encoded[: max_bytes // 2]}


__all__ = ["MASK", "redact", "redact_text", "truncate"]

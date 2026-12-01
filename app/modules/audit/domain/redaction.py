"""Redaction of audit detail: secrets never reach ``audit.events``.

Pure and deterministic. Producers already pass safe summaries; this is the second line of defence:
secret-looking keys are masked, long strings truncated, nesting bounded and the whole document
capped so a careless caller cannot turn audit into a payload store.
"""

from __future__ import annotations

import json
import re
from typing import Any

REDACTED = "[redacted]"
MAX_STRING = 512
MAX_ITEMS = 50
MAX_DEPTH = 4
MAX_BYTES = 8 * 1024

_SECRET_KEY = re.compile(
    r"(pass(word|wd)?|secret|token|api[_-]?key|private[_-]?key|authorization|credential|"
    r"cookie|session[_-]?key|access[_-]?key)",
    re.IGNORECASE,
)
# A value that *looks* like a credential, whatever its key: Octopoda API tokens, bearer headers,
# AWS access key ids, PEM blocks.
_SECRET_VALUE = re.compile(
    r"(oct_[A-Za-z0-9]+_[A-Za-z0-9]+|bearer\s+\S+|AKIA[0-9A-Z]{16}|-----BEGIN )", re.IGNORECASE
)


def redact(detail: dict[str, Any] | None) -> dict[str, Any]:
    if not detail:
        return {}
    cleaned = _clean(detail, 0)
    assert isinstance(cleaned, dict)  # noqa: S101 - _clean maps a dict to a dict
    encoded = json.dumps(cleaned, default=str, ensure_ascii=False)
    if len(encoded.encode("utf-8")) > MAX_BYTES:
        return {"truncated": True, "keys": sorted(cleaned)[:MAX_ITEMS]}
    return cleaned


def _clean(value: Any, depth: int) -> Any:  # noqa: PLR0911 - one branch per JSON type
    if depth > MAX_DEPTH:
        return "[depth]"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= MAX_ITEMS:
                out["…"] = f"{len(value) - MAX_ITEMS} more"
                break
            name = str(key)
            out[name] = REDACTED if _SECRET_KEY.search(name) else _clean(item, depth + 1)
        return out
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        cleaned = [_clean(item, depth + 1) for item in items[:MAX_ITEMS]]
        if len(items) > MAX_ITEMS:
            cleaned.append(f"… {len(items) - MAX_ITEMS} more")
        return cleaned
    if isinstance(value, str):
        if _SECRET_VALUE.search(value):
            return REDACTED
        return value if len(value) <= MAX_STRING else value[:MAX_STRING] + "…"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _clean(str(value), depth)


__all__ = ["REDACTED", "redact"]

"""What a model sees: redacted, truncated, fenced data, and the conversation so far.

Everything that comes from tools, the graph or the person's history is passed through
``domain.redaction`` (secrets, keys, account ids) and wrapped in ``<tool_output>`` / ``<facts>``
fences that the system prompt declares to be data, never instructions (A-AG-11).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from app.modules.agents.domain.redaction import redact, redact_text, truncate
from app.modules.agents.ports.outbound import JsonDict, ToolSpec

MAX_TOOL_BYTES = 6_000
MAX_FACT_BYTES = 12_000
#: The design catalog is a contract, not context: a truncated preview hides whole kinds.
MAX_CATALOG_BYTES = 64_000
HISTORY_TURNS = 12
_FENCE_BREAK = ("</tool_output", "</facts", "<tool_output", "<facts")


def _clean(text: str) -> str:
    """Neutralise anything in data that tries to close or open our fences."""
    for token in _FENCE_BREAK:
        text = text.replace(token, token.replace("<", "\u2039"))
    return text


def dumps(value: Any, *, max_bytes: int) -> str:
    safe = truncate(redact(value), max_bytes=max_bytes)
    return _clean(json.dumps(safe, ensure_ascii=False, separators=(",", ":"), default=str))


def fence_tool(name: str, result: Any) -> str:
    return f'<tool_output tool="{name}">\n{dumps(result, max_bytes=MAX_TOOL_BYTES)}\n</tool_output>'


def fence_facts(facts: Any, *, label: str = "facts", max_bytes: int = MAX_FACT_BYTES) -> str:
    return f'<facts name="{label}">\n{dumps(facts, max_bytes=max_bytes)}\n</facts>'


def fence_text(text: str, *, label: str) -> str:
    return f'<facts name="{label}">\n{_clean(redact_text(text))}\n</facts>'


def history_messages(history: Sequence[JsonDict]) -> list[BaseMessage]:
    """Earlier turns as chat messages (redacted, last ``HISTORY_TURNS``)."""
    messages: list[BaseMessage] = []
    for turn in list(history)[-HISTORY_TURNS:]:
        text = redact_text(str(turn.get("text") or ""))[:4_000]
        if not text:
            continue
        if turn.get("role") == "assistant":
            messages.append(AIMessage(content=text))
        else:
            messages.append(HumanMessage(content=text))
    return messages


def history_text(history: Sequence[JsonDict]) -> str:
    lines = [
        f"{turn.get('role', 'user')}: {redact_text(str(turn.get('text') or ''))[:600]}"
        for turn in list(history)[-6:]
        if turn.get("text")
    ]
    return "\n".join(lines)


def tool_schemas(specs: Sequence[ToolSpec], allowed: Sequence[str]) -> list[JsonDict]:
    """OpenAI function definitions for the allowed tools (the versioned ``TOOL_SPECS`` contract)."""
    wanted = set(allowed)
    return [
        {
            "type": "function",
            "function": {"name": spec.name, "description": spec.description, "parameters": spec.parameters},
        }
        for spec in specs
        if spec.name in wanted and not spec.writes
    ]


__all__ = [
    "dumps",
    "fence_facts",
    "fence_text",
    "fence_tool",
    "history_messages",
    "history_text",
    "tool_schemas",
]

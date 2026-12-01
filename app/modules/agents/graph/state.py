"""JSON-serializable LangGraph state."""

from typing import Any, TypedDict


class AgentState(TypedDict, total=False):
    request: dict[str, Any]
    context: dict[str, Any]
    plan: list[str]
    draft_text: str
    draft_title: str
    draft_rationale: str
    ops: list[dict[str, Any]]
    diagnostics: list[dict[str, Any]]
    repair_attempts: int
    proposal_id: str | None
    reply: str
    sources: list[dict[str, Any]]
    report: dict[str, Any]
    error: dict[str, str] | None

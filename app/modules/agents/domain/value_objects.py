"""Agents value objects."""

from enum import StrEnum

EMBEDDING_DIMENSIONS = 1536  # text-embedding-3-small / Titan v2 (1024 → pad or change per corpus)


class SessionStatus(StrEnum):
    ACTIVE = "active"
    WAITING = "waiting"  # interrupted for human approval
    CLOSED = "closed"
    ERROR = "error"


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"
    SYSTEM = "system"


class AgentRunStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"


class ToolCallStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
    DENIED = "denied"  # disabled tool / missing scope / apply attempt


class PolicyDecision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"

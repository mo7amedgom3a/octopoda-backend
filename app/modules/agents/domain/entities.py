"""Agents entities: chat sessions, transcripts, agent runs, tool calls (including external MCP
calls) and the knowledge corpus used by ``search_knowledge``. Agents never write the graph:
they create proposals through the warehouse."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import Field

from app.modules.agents.domain.value_objects import (
    AgentRunStatus,
    MessageRole,
    PolicyDecision,
    SessionStatus,
    ToolCallStatus,
)
from app.shared.clock import utcnow
from app.shared.entity import Entity
from app.shared.vocabulary import ActorRef


class AgentSession(Entity):
    org_id: UUID
    project_id: UUID
    architecture_id: UUID | None = None
    user_id: UUID | None = None
    client: str  # 'studio' | 'claude-code' | 'cursor' | 'mcp'
    status: SessionStatus = SessionStatus.ACTIVE
    state: dict[str, Any] = {}
    token_budget: int | None = None
    tokens_used: int = 0
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    closed_at: datetime | None = None


class AgentMessage(Entity):
    org_id: UUID
    session_id: UUID
    seq: int
    role: MessageRole
    content: dict[str, Any]  # {text, parts, toolCallId, ...} — redacted before storage
    created_at: datetime = Field(default_factory=utcnow)


class AgentRun(Entity):
    org_id: UUID
    session_id: UUID
    agent: str = "chat"  # AgentKind value the run started with
    workflow_id: str | None = None
    model: str  # runtime/model id, e.g. 'mock/v1' or 'openai/gpt-…'
    #: Final structured output: reply, plan steps, review verdict, cost delta, notes.
    report: dict[str, Any] | None = None
    status: AgentRunStatus = AgentRunStatus.RUNNING
    input_tokens: int = 0
    output_tokens: int = 0
    cost_micros: int = 0
    proposal_id: UUID | None = None
    error: dict[str, Any] | None = None
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None


class ToolCall(Entity):
    """Every agent/MCP tool call is recorded (AG-3). ``session_id`` is null for MCP clients."""

    org_id: UUID
    session_id: UUID | None = None
    run_id: UUID | None = None
    actor: ActorRef
    tool: str
    args: dict[str, Any] = {}  # redacted
    result: dict[str, Any] | None = None  # truncated/redacted
    status: ToolCallStatus
    policy_decision: PolicyDecision
    latency_ms: int | None = None
    created_at: datetime = Field(default_factory=utcnow)


class KnowledgeChunk(Entity):
    """A retrievable passage with its embedding (pgvector). ``org_id`` None = global corpus."""

    org_id: UUID | None = None
    corpus: str  # 'aws-docs' | 'well-architected' | 'org-adrs'
    source_uri: str
    service: str | None = None
    region: str | None = None
    content: str
    metadata: dict[str, Any] = {}
    embedding: list[float]
    created_at: datetime = Field(default_factory=utcnow)

"""Agents tables (Postgres schema ``agents``).

LangGraph checkpoint tables (``checkpoints``, ``checkpoint_writes`` …) are created by the
library's Postgres saver in this schema, not by our migrations.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mixins import CreatedAtMixin, IdMixin, TenantMixin, TimestampsMixin
from app.core.db.types import JSONB, Vector, index, str_enum
from app.modules.agents.domain.value_objects import (
    EMBEDDING_DIMENSIONS,
    AgentRunStatus,
    MessageRole,
    PolicyDecision,
    SessionStatus,
    ToolCallStatus,
)

SCHEMA = "agents"


class AgentSessionRow(IdMixin, TenantMixin, TimestampsMixin, Base):
    __tablename__ = "sessions"
    __table_args__ = (
        index("sessions", "org_id", "project_id", "created_at"),
        index("sessions", "user_id"),
        {"schema": SCHEMA},
    )

    project_id: Mapped[UUID] = mapped_column(sa.Uuid())
    architecture_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    user_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    client: Mapped[str] = mapped_column(sa.String(64))
    status: Mapped[SessionStatus] = mapped_column(str_enum(SessionStatus))
    state: Mapped[dict[str, Any]] = mapped_column(JSONB)
    token_budget: Mapped[int | None] = mapped_column(sa.Integer())
    tokens_used: Mapped[int] = mapped_column(sa.Integer())
    closed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class AgentMessageRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "messages"
    __table_args__ = (
        index("messages", "session_id", "seq", unique=True),
        index("messages", "org_id", "session_id"),
        {"schema": SCHEMA},
    )

    session_id: Mapped[UUID] = mapped_column(sa.Uuid())
    seq: Mapped[int] = mapped_column(sa.Integer())
    role: Mapped[MessageRole] = mapped_column(str_enum(MessageRole))
    content: Mapped[dict[str, Any]] = mapped_column(JSONB)


class AgentRunRow(IdMixin, TenantMixin, Base):
    __tablename__ = "runs"
    __table_args__ = (
        index("runs", "org_id", "session_id"),
        index("runs", "workflow_id"),
        {"schema": SCHEMA},
    )

    session_id: Mapped[UUID] = mapped_column(sa.Uuid())
    agent: Mapped[str] = mapped_column(sa.String(32))
    workflow_id: Mapped[str | None] = mapped_column(sa.String(255))
    model: Mapped[str] = mapped_column(sa.String(128))
    report: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[AgentRunStatus] = mapped_column(str_enum(AgentRunStatus))
    input_tokens: Mapped[int] = mapped_column(sa.Integer())
    output_tokens: Mapped[int] = mapped_column(sa.Integer())
    cost_micros: Mapped[int] = mapped_column(sa.BigInteger())
    proposal_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    last_seq: Mapped[int] = mapped_column(sa.Integer())
    started_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class LlmCallRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "llm_calls"
    __table_args__ = (
        index("llm_calls", "run_id"),
        index("llm_calls", "org_id", "created_at"),
        {"schema": SCHEMA},
    )

    run_id: Mapped[UUID] = mapped_column(sa.Uuid())
    agent: Mapped[str] = mapped_column(sa.String(32))
    node: Mapped[str] = mapped_column(sa.String(64))
    model: Mapped[str] = mapped_column(sa.String(128))
    input_tokens: Mapped[int] = mapped_column(sa.Integer())
    output_tokens: Mapped[int] = mapped_column(sa.Integer())
    latency_ms: Mapped[int] = mapped_column(sa.Integer())
    cost_micros: Mapped[int] = mapped_column(sa.BigInteger())


class ToolCallRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "tool_calls"
    __table_args__ = (
        index("tool_calls", "org_id", "created_at"),
        index("tool_calls", "session_id"),
        index("tool_calls", "run_id"),
        {"schema": SCHEMA},
    )

    session_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    run_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    actor: Mapped[dict[str, Any]] = mapped_column(JSONB)
    tool: Mapped[str] = mapped_column(sa.String(64))
    args: Mapped[dict[str, Any]] = mapped_column(JSONB)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[ToolCallStatus] = mapped_column(str_enum(ToolCallStatus))
    policy_decision: Mapped[PolicyDecision] = mapped_column(str_enum(PolicyDecision))
    latency_ms: Mapped[int | None] = mapped_column(sa.Integer())


class KnowledgeChunkRow(IdMixin, CreatedAtMixin, Base):
    """Optional tenant: ``org_id`` null for the global corpus."""

    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        index("knowledge_chunks", "org_id", "corpus"),
        index("knowledge_chunks", "corpus", "service", "region"),
        index(
            "knowledge_chunks",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        index(
            "knowledge_chunks",
            "org_id",
            "corpus",
            "source_uri",
            "content_hash",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        {"schema": SCHEMA},
    )

    org_id: Mapped[UUID | None] = mapped_column(sa.Uuid(), sort_order=-90)
    corpus: Mapped[str] = mapped_column(sa.String(64))
    source_uri: Mapped[str] = mapped_column(sa.Text())
    service: Mapped[str | None] = mapped_column(sa.String(64))
    region: Mapped[str | None] = mapped_column(sa.String(32))
    title: Mapped[str] = mapped_column(sa.Text())
    content: Mapped[str] = mapped_column(sa.Text())
    content_hash: Mapped[str] = mapped_column(sa.String(64))
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB)
    #: Null until an embeddings model is configured (keyword search still works).
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    # Keyword search: an expression GIN index over title (A) + content (B), created by migration
    # 0012 (``infrastructure.knowledge.TSV``); there is no stored tsvector column.

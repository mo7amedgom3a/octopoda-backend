"""Persistence ports for agent sessions, transcripts, runs and tool calls."""

from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from app.modules.agents.domain.entities import AgentMessage, AgentRun, AgentSession, ToolCall


class AgentSessionRepository(Protocol):
    async def get(self, session_id: UUID) -> AgentSession | None: ...

    async def insert(self, session: AgentSession) -> None: ...

    async def update(self, session: AgentSession) -> None: ...


class AgentMessageRepository(Protocol):
    async def append(self, message: AgentMessage) -> AgentMessage:
        """Insert with the next ``seq`` of the session (assigned here)."""
        ...

    async def list_for_session(self, session_id: UUID, *, limit: int) -> list[AgentMessage]:
        """Oldest first; the newest ``limit`` messages."""
        ...


class AgentRunRepository(Protocol):
    async def get(self, run_id: UUID) -> AgentRun | None: ...

    async def insert(self, run: AgentRun) -> None: ...

    async def update(self, run: AgentRun) -> None: ...

    async def active_for_session(self, session_id: UUID) -> AgentRun | None: ...

    async def list_for_session(self, session_id: UUID, *, limit: int) -> list[AgentRun]: ...


class ToolCallRepository(Protocol):
    async def insert(self, call: ToolCall) -> None: ...

    async def list_for_runs(self, run_ids: Sequence[UUID]) -> list[ToolCall]: ...

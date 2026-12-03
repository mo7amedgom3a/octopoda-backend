"""Persistence ports for agent sessions, transcripts, runs and tool calls."""

from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from app.modules.agents.domain.entities import AgentMessage, AgentRun, AgentSession, LlmCall, ToolCall
from app.modules.agents.domain.value_objects import AgentRunStatus
from app.shared.pagination import CursorKey


class AgentSessionRepository(Protocol):
    async def get(self, session_id: UUID) -> AgentSession | None: ...

    async def insert(self, session: AgentSession) -> None: ...

    async def update(self, session: AgentSession) -> None: ...

    async def find(
        self,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        *,
        after: CursorKey | None,
        limit: int,
    ) -> list[AgentSession]:
        """Newest first; ``after`` is the ordering key of the last row of the previous page."""
        ...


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

    async def status_of(self, run_id: UUID) -> AgentRunStatus | None:
        """The committed status, read fresh (a cancel may come from another process)."""
        ...

    async def set_seq(self, run_id: UUID, seq: int) -> None: ...


class LlmCallRepository(Protocol):
    async def insert_many(self, calls: Sequence[LlmCall]) -> None: ...

    async def list_for_run(self, run_id: UUID) -> list[LlmCall]: ...


class ToolCallRepository(Protocol):
    async def insert(self, call: ToolCall) -> None: ...

    async def save(self, call: ToolCall) -> None:
        """Insert, or finish a call recorded at start (same id)."""
        ...

    async def get(self, call_id: UUID) -> ToolCall | None: ...

    async def list_for_runs(self, run_ids: Sequence[UUID]) -> list[ToolCall]: ...

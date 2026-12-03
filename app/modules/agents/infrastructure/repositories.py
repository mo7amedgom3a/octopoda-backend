"""SQL implementations of the agents repository ports."""

from collections.abc import Sequence
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.agents.domain.entities import AgentMessage, AgentRun, AgentSession, LlmCall, ToolCall
from app.modules.agents.domain.value_objects import AgentRunStatus
from app.modules.agents.infrastructure.models import (
    AgentMessageRow,
    AgentRunRow,
    AgentSessionRow,
    LlmCallRow,
    ToolCallRow,
)
from app.shared.pagination import CursorKey


class SqlAgentSessionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, session_id: UUID) -> AgentSession | None:
        row = await self._session.get(AgentSessionRow, session_id)
        return to_entity(AgentSession, row) if row is not None else None

    async def insert(self, session: AgentSession) -> None:
        self._session.add(to_row(session, AgentSessionRow))
        await self._session.flush()

    async def update(self, session: AgentSession) -> None:
        values = to_values(session, AgentSessionRow)
        values.pop("id", None)
        await self._session.execute(
            sa.update(AgentSessionRow).where(AgentSessionRow.id == session.id).values(**values)
        )

    async def find(
        self,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        *,
        after: CursorKey | None,
        limit: int,
    ) -> list[AgentSession]:
        stmt = sa.select(AgentSessionRow).where(
            AgentSessionRow.org_id == org_id,
            AgentSessionRow.project_id == project_id,
            AgentSessionRow.architecture_id == architecture_id,
        )
        if after is not None:
            stmt = stmt.where(
                sa.tuple_(AgentSessionRow.created_at, AgentSessionRow.id) < sa.tuple_(after[0], after[1])
            )
        stmt = stmt.order_by(AgentSessionRow.created_at.desc(), AgentSessionRow.id.desc()).limit(limit)
        rows = (await self._session.scalars(stmt)).all()
        return [to_entity(AgentSession, row) for row in rows]


class SqlAgentMessageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def append(self, message: AgentMessage) -> AgentMessage:
        latest = await self._session.scalar(
            sa.select(sa.func.max(AgentMessageRow.seq)).where(
                AgentMessageRow.session_id == message.session_id
            )
        )
        stored = message.model_copy(update={"seq": int(latest or 0) + 1})
        self._session.add(to_row(stored, AgentMessageRow))
        await self._session.flush()
        return stored

    async def list_for_session(self, session_id: UUID, *, limit: int) -> list[AgentMessage]:
        rows = (
            await self._session.scalars(
                sa.select(AgentMessageRow)
                .where(AgentMessageRow.session_id == session_id)
                .order_by(AgentMessageRow.seq.desc())
                .limit(limit)
            )
        ).all()
        return [to_entity(AgentMessage, row) for row in reversed(rows)]


class SqlAgentRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, run_id: UUID) -> AgentRun | None:
        row = await self._session.scalar(sa.select(AgentRunRow).where(AgentRunRow.id == run_id).limit(1))
        return to_entity(AgentRun, row) if row is not None else None

    async def insert(self, run: AgentRun) -> None:
        self._session.add(to_row(run, AgentRunRow))
        await self._session.flush()

    async def update(self, run: AgentRun) -> None:
        values = to_values(run, AgentRunRow)
        values.pop("id", None)
        await self._session.execute(sa.update(AgentRunRow).where(AgentRunRow.id == run.id).values(**values))

    async def active_for_session(self, session_id: UUID) -> AgentRun | None:
        row = await self._session.scalar(
            sa.select(AgentRunRow)
            .where(AgentRunRow.session_id == session_id, AgentRunRow.status == AgentRunStatus.RUNNING)
            .limit(1)
        )
        return to_entity(AgentRun, row) if row is not None else None

    async def list_for_session(self, session_id: UUID, *, limit: int) -> list[AgentRun]:
        rows = await self._session.scalars(
            sa.select(AgentRunRow)
            .where(AgentRunRow.session_id == session_id)
            .order_by(AgentRunRow.started_at.desc(), AgentRunRow.id.desc())
            .limit(limit)
        )
        return [to_entity(AgentRun, row) for row in rows.all()]

    async def status_of(self, run_id: UUID) -> AgentRunStatus | None:
        value = await self._session.scalar(
            sa.select(AgentRunRow.status)
            .where(AgentRunRow.id == run_id)
            .execution_options(populate_existing=True)
        )
        return AgentRunStatus(value) if value is not None else None

    async def set_seq(self, run_id: UUID, seq: int) -> None:
        await self._session.execute(
            sa.update(AgentRunRow).where(AgentRunRow.id == run_id).values(last_seq=seq)
        )


class SqlToolCallRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert(self, call: ToolCall) -> None:
        self._session.add(to_row(call, ToolCallRow))
        await self._session.flush()

    async def save(self, call: ToolCall) -> None:
        await self._session.merge(to_row(call, ToolCallRow))
        await self._session.flush()

    async def get(self, call_id: UUID) -> ToolCall | None:
        row = await self._session.get(ToolCallRow, call_id)
        return to_entity(ToolCall, row) if row is not None else None

    async def list_for_runs(self, run_ids: Sequence[UUID]) -> list[ToolCall]:
        if not run_ids:
            return []
        rows = await self._session.scalars(
            sa.select(ToolCallRow)
            .where(ToolCallRow.run_id.in_(list(run_ids)))
            .order_by(ToolCallRow.created_at, ToolCallRow.id)
        )
        return [to_entity(ToolCall, row) for row in rows.all()]


class SqlLlmCallRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert_many(self, calls: Sequence[LlmCall]) -> None:
        if not calls:
            return
        self._session.add_all([to_row(call, LlmCallRow) for call in calls])
        await self._session.flush()

    async def list_for_run(self, run_id: UUID) -> list[LlmCall]:
        rows = await self._session.scalars(
            sa.select(LlmCallRow).where(LlmCallRow.run_id == run_id).order_by(LlmCallRow.created_at)
        )
        return [to_entity(LlmCall, row) for row in rows.all()]

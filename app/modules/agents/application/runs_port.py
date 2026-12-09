"""``AgentRunsPort``: another module starts an agent run as a person and reads how it ended.

Repository onboarding (git_integration) uses it to design from a repository without Terraform
(``planner`` with ``context.onboarding``) and to assess a proposal (``assess``). Same rules as the
API: the actor must be allowed to use the agents, the message is idempotent per key, and the run
is launched after its rows are committed (the launcher loads them in its own session).
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.session import session_scope
from app.modules.agents.application.launcher import RunLauncher
from app.modules.agents.application.sessions import AgentService, ArchitectureScope
from app.modules.agents.domain.entities import AgentMessage
from app.modules.agents.domain.value_objects import MessageRole
from app.modules.agents.ports.inbound import AgentRunRef, AgentRunStart, AgentRunState
from app.shared.authz import ActorContext

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


class AgentRunsFacade:
    def __init__(
        self,
        services: Callable[[AsyncSession], AgentService],
        launcher: RunLauncher,
        *,
        sessions: SessionFactory = session_scope,
    ) -> None:
        self._services = services
        self._launcher = launcher
        self._sessions = sessions

    async def start(self, actor: ActorContext, request: AgentRunStart) -> AgentRunRef:
        async with self._sessions() as db:
            service = self._services(db)
            agent_session = await service.start_session(
                actor,
                ArchitectureScope(
                    org_id=request.org_id,
                    project_id=request.project_id,
                    architecture_id=request.architecture_id,
                    slug=request.architecture,
                    region=request.region,
                ),
                client=request.client,
                title=request.title,
            )
            run, ticket = await service.send_message(
                actor,
                agent_session,
                text=request.text,
                agent=request.agent,
                context=request.context,
                idempotency_key=request.idempotency_key or f"{request.client}-{agent_session.id}",
            )
            await db.commit()
        if ticket is not None:
            await self._launcher.start(ticket)
        return AgentRunRef(session_id=agent_session.id, run_id=run.id)

    async def state(self, run_id: UUID) -> AgentRunState | None:
        async with self._sessions() as db:
            service = self._services(db)
            run = await service.load_run(run_id)
            if run is None:
                return None
            reply = await _last_reply(service, run.session_id)
        report = dict(run.report or {})
        return AgentRunState(
            status=run.status.value,
            proposal_id=run.proposal_id,
            report=report,
            error=run.error,
            reply=reply,
        )


async def _last_reply(service: AgentService, session_id: UUID) -> str | None:
    messages: list[AgentMessage] = await service.messages(session_id, limit=5)
    for message in reversed(messages):
        if message.role is MessageRole.ASSISTANT:
            text = message.content.get("text")
            return str(text)[:4000] if text else None
    return None


__all__ = ["AgentRunsFacade"]

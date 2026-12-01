"""Execute one agent run in the background: runtime + tools + streaming + the final record.

The runner owns everything around the runtime, so swapping ``mock`` for LangGraph changes none of
it: the run row and its status, ``agents.tool_calls``, the assistant message, audit, and the WS
stream. Events go through the transactional outbox (``agent.node``, ``agent.token``,
``agent.tool_call``, ``agent.tool_result``, ``agent.proposal``, ``agent.done``, ``agent.error``)
on the architecture channel, committed as they happen so the studio sees progress live.

In-process (``asyncio`` task, like the import and scan runners). A Temporal ``AgentRunWorkflow``
can wrap ``AgentRunner.run`` later without changing its contract.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import outbox
from app.core.events.models import OutboxEvent
from app.core.ids import IdPrefix, encode
from app.core.logging import get_logger
from app.modules.agents.application.tools import RunCancelledError, ToolBox, ToolScope
from app.modules.agents.domain.entities import AgentMessage, AgentRun, ToolCall
from app.modules.agents.domain.redaction import redact, redact_text
from app.modules.agents.domain.repositories import (
    AgentMessageRepository,
    AgentRunRepository,
    AgentSessionRepository,
    ToolCallRepository,
)
from app.modules.agents.domain.value_objects import (
    AgentRunStatus,
    MessageRole,
    PolicyDecision,
    ToolCallStatus,
)
from app.modules.agents.ports.outbound import AgentRequest, AgentRuntime, JsonDict, ToolBackends
from app.shared.audit import AuditAction, AuditEntry, AuditOutcome, AuditTrail
from app.shared.authz import ActorContext
from app.shared.clock import utcnow
from app.shared.vocabulary import ActorRef, ActorType

log = get_logger(__name__)

AGGREGATE = "agent_session"
BRIEF_TEXT = 200
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


@dataclass(slots=True)
class RunStores:
    sessions: AgentSessionRepository
    messages: AgentMessageRepository
    runs: AgentRunRepository
    tool_calls: ToolCallRepository
    backends: ToolBackends
    audit: AuditTrail


@dataclass(frozen=True, slots=True)
class RunTicket:
    """Everything a background run needs that is not in the database."""

    run_id: UUID
    requested_by: ActorContext  # the person; the agent proposes with their role, never more
    request: AgentRequest


#: Runs the person asked to cancel (checked before every tool call and token chunk).
_CANCELLED: set[UUID] = set()
_TASKS: set[asyncio.Task[None]] = set()


def request_cancel(run_id: UUID) -> None:
    _CANCELLED.add(run_id)


def agent_actor(person: ActorContext, agent: str) -> ActorContext:
    """The agent acts under its own name with the person's role and project scope."""
    return ActorContext(
        actor=ActorRef(
            type=ActorType.AGENT,
            id=f"octopoda-{agent}",
            name=f"Octopoda {agent} agent",
            client="studio",
        ),
        org_id=person.org_id,
        org_slug=person.org_slug,
        role=person.role,
        scopes=person.scopes,
        project_ids=person.project_ids,
        token_id=person.token_id,
    )


@dataclass(slots=True)
class _Channel:
    """``RunEmitter`` + ``ToolChannel`` for one run, writing through the runner's session."""

    db: AsyncSession
    stores: RunStores
    run: AgentRun
    architecture_id: UUID
    tool_actor: ActorRef
    delay: float
    seq: int = 0
    reply: list[str] = field(default_factory=list)

    async def node(self, name: str, *, agent: str, detail: JsonDict | None = None) -> None:
        await self._event("agent.node", {"node": name, "agent": agent, "detail": redact(detail or {})})
        await self._pace()

    async def token(self, text: str) -> None:
        if await self.cancelled():
            raise RunCancelledError
        self.reply.append(text)
        await self._event("agent.token", {"text": redact_text(text)})
        await self._pace()

    async def tool_started(self, call_id: UUID, name: str, arguments: JsonDict) -> None:
        await self._event(
            "agent.tool_call",
            {"toolCallId": encode(IdPrefix.TOOL_CALL, call_id), "tool": name, "arguments": _brief(arguments)},
        )

    async def tool_finished(
        self,
        call_id: UUID,
        name: str,
        *,
        arguments: JsonDict,
        result: JsonDict,
        ok: bool,
        denied: bool,
        latency_ms: int,
    ) -> None:
        await self.stores.tool_calls.insert(
            ToolCall(
                id=call_id,
                org_id=self.run.org_id,
                session_id=self.run.session_id,
                run_id=self.run.id,
                actor=self.tool_actor,
                tool=name,
                args=arguments,
                result=result,
                status=ToolCallStatus.DENIED
                if denied
                else (ToolCallStatus.OK if ok else ToolCallStatus.ERROR),
                policy_decision=PolicyDecision.DENY if denied else PolicyDecision.ALLOW,
                latency_ms=latency_ms,
            )
        )
        await self._event(
            "agent.tool_result",
            {
                "toolCallId": encode(IdPrefix.TOOL_CALL, call_id),
                "tool": name,
                "ok": ok,
                "denied": denied,
                "latencyMs": latency_ms,
                "summary": _brief(result),
            },
        )
        await self._pace()

    async def cancelled(self) -> bool:
        return self.run.id in _CANCELLED

    async def event(self, event_type: str, payload: JsonDict) -> None:
        await self._event(event_type, payload)

    async def _event(self, event_type: str, payload: JsonDict) -> None:
        self.seq += 1
        await outbox.write(
            self.db,
            OutboxEvent(
                org_id=self.run.org_id,
                event_type=event_type,
                aggregate_type=AGGREGATE,
                aggregate_id=self.run.session_id,
                architecture_id=self.architecture_id,
                payload={
                    "sessionId": encode(IdPrefix.SESSION, self.run.session_id),
                    "runId": encode(IdPrefix.AGENT_RUN, self.run.id),
                    "seq": self.seq,
                    **payload,
                },
            ),
        )
        await self.db.commit()  # stream: every event is visible to the relay immediately

    async def _pace(self) -> None:
        if self.delay:
            await asyncio.sleep(self.delay)


class AgentRunner:
    def __init__(
        self,
        *,
        runtime: AgentRuntime,
        sessions: SessionFactory,
        stores: Callable[[AsyncSession], RunStores],
        timeout_seconds: float = 120.0,
        step_delay_ms: int = 0,
    ) -> None:
        self._runtime = runtime
        self._sessions = sessions
        self._stores = stores
        self._timeout = timeout_seconds
        self._delay = step_delay_ms / 1000

    async def run(self, ticket: RunTicket) -> None:
        try:
            async with self._sessions() as db:
                await self._run(db, ticket)
        except Exception as exc:  # noqa: BLE001 - the run row is the failure surface
            log.warning("agents.run_crashed", run_id=str(ticket.run_id), error=str(exc))
            await self._mark_crashed(ticket, exc)
        finally:
            _CANCELLED.discard(ticket.run_id)

    async def _run(self, db: AsyncSession, ticket: RunTicket) -> None:
        stores = self._stores(db)
        run = await stores.runs.get(ticket.run_id)
        if run is None or run.status != AgentRunStatus.RUNNING:
            return
        agent_session = await stores.sessions.get(run.session_id)
        if agent_session is None or agent_session.architecture_id is None:
            return
        actor = agent_actor(ticket.requested_by, ticket.request.agent)
        channel = _Channel(
            db=db,
            stores=stores,
            run=run,
            architecture_id=agent_session.architecture_id,
            tool_actor=actor.actor,
            delay=self._delay,
        )
        tools = ToolBox(
            ToolScope(
                org_id=run.org_id,
                architecture_id=agent_session.architecture_id,
                architecture=ticket.request.architecture,
                agent_actor=actor,
                project_id=agent_session.project_id,
            ),
            stores.backends,
            channel,
        )
        await channel.node("start", agent=ticket.request.agent, detail={"runtime": self._runtime.name})
        status, error = AgentRunStatus.SUCCEEDED, None
        outcome = None
        try:
            outcome = await asyncio.wait_for(self._runtime.run(ticket.request, tools, channel), self._timeout)
        except RunCancelledError:
            status = AgentRunStatus.CANCELLED
        except TimeoutError:
            status, error = (
                AgentRunStatus.FAILED,
                {"code": "OCTO_AGENT_504_TIMEOUT", "message": "The run timed out"},
            )
        except Exception as exc:  # noqa: BLE001 - a runtime failure is visible, never silent
            status = AgentRunStatus.FAILED
            error = {"code": "OCTO_AGENT_500_RUNTIME", "message": f"{exc.__class__.__name__}: {exc}"[:500]}

        fresh = await stores.runs.get(run.id)
        if fresh is not None and fresh.status == AgentRunStatus.CANCELLED:
            status = AgentRunStatus.CANCELLED  # cancelled from the API while finishing
        run.status = status
        run.error = error
        run.finished_at = utcnow()
        reply = outcome.reply if outcome is not None else ""
        if outcome is not None and status == AgentRunStatus.SUCCEEDED:
            run.proposal_id = UUID(outcome.proposal_id) if outcome.proposal_id else None
            run.report = redact(outcome.report)
            run.input_tokens = outcome.input_tokens or tools.result_bytes // 4
            run.output_tokens = outcome.output_tokens or len(reply) // 4
        await stores.runs.update(run)
        agent_session.tokens_used += run.input_tokens + run.output_tokens
        agent_session.updated_at = utcnow()
        await stores.sessions.update(agent_session)

        text = (
            reply
            if status == AgentRunStatus.SUCCEEDED
            else _failure_text(status, error, "".join(channel.reply))
        )
        await stores.messages.append(
            AgentMessage(
                org_id=run.org_id,
                session_id=run.session_id,
                seq=0,
                role=MessageRole.ASSISTANT,
                content=redact(
                    {
                        "text": text,
                        "agent": ticket.request.agent,
                        "runId": encode(IdPrefix.AGENT_RUN, run.id),
                        "proposalId": encode(IdPrefix.PROPOSAL, run.proposal_id) if run.proposal_id else None,
                        "sources": outcome.sources if outcome is not None else [],
                        "status": status.value,
                    }
                ),
            )
        )
        if run.proposal_id is not None:
            await channel.event(
                "agent.proposal",
                {
                    "proposalId": encode(IdPrefix.PROPOSAL, run.proposal_id),
                    "costDelta": (run.report or {}).get("cost"),
                    "title": (run.report or {}).get("title"),
                },
            )
        if status == AgentRunStatus.FAILED:
            await channel.event("agent.error", {"error": error})
        await stores.audit.record(
            AuditEntry(
                org_id=run.org_id,
                actor=ticket.requested_by.actor,
                action=AuditAction.AGENT_RUN,
                subject_type="agent_run",
                subject_id=encode(IdPrefix.AGENT_RUN, run.id),
                outcome=AuditOutcome.SUCCESS if status == AgentRunStatus.SUCCEEDED else AuditOutcome.FAILURE,
                project_id=agent_session.project_id,
                architecture_id=agent_session.architecture_id,
                detail={
                    "agent": ticket.request.agent,
                    "runtime": self._runtime.name,
                    "status": status.value,
                    "toolCalls": tools.calls,
                    "proposalId": encode(IdPrefix.PROPOSAL, run.proposal_id) if run.proposal_id else None,
                },
            )
        )
        await channel.event(
            "agent.done",
            {
                "status": status.value,
                "proposalId": encode(IdPrefix.PROPOSAL, run.proposal_id) if run.proposal_id else None,
            },
        )

    async def _mark_crashed(self, ticket: RunTicket, exc: Exception) -> None:
        try:
            async with self._sessions() as db:
                stores = self._stores(db)
                run = await stores.runs.get(ticket.run_id)
                if run is not None and run.status == AgentRunStatus.RUNNING:
                    run.status = AgentRunStatus.FAILED
                    run.error = {"code": "OCTO_AGENT_500_RUNTIME", "message": str(exc)[:500]}
                    run.finished_at = utcnow()
                    await stores.runs.update(run)
                    await db.commit()
        except Exception:  # noqa: BLE001 - nothing more to record
            return


def start_in_process(runner: AgentRunner, ticket: RunTicket) -> None:
    task = asyncio.create_task(runner.run(ticket), name=f"agent-{ticket.run_id}")
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def _brief(value: Any) -> Any:
    """A small, display-safe summary of tool arguments/results for the stream."""
    if not isinstance(value, dict):
        return value
    brief: JsonDict = {}
    for key, item in list(value.items())[:12]:
        if isinstance(item, list):
            brief[key] = {"count": len(item)}
        elif isinstance(item, dict):
            brief[key] = {"keys": sorted(item)[:8]} if key != "error" else item
        elif isinstance(item, str) and len(item) > BRIEF_TEXT:
            brief[key] = item[:BRIEF_TEXT] + "…"
        else:
            brief[key] = item
    return brief


def _failure_text(status: AgentRunStatus, error: JsonDict | None, partial: str) -> str:
    if status == AgentRunStatus.CANCELLED:
        return (partial + "\n\n_(cancelled)_").strip()
    return f"The run failed: {(error or {}).get('message', 'unknown error')}"


__all__ = ["AgentRunner", "RunStores", "RunTicket", "agent_actor", "request_cancel", "start_in_process"]

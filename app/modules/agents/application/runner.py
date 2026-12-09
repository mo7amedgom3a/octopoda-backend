"""Execute one agent run in the background: runtime + tools + streaming + the final record.

The runner owns everything around the runtime, so swapping ``mock`` for LangGraph changes none of
it: the run row and its status, ``agents.tool_calls``, the assistant message, audit, and the WS
stream. Events go through the transactional outbox (``agent.node``, ``agent.token``,
``agent.tool_call``, ``agent.tool_result``, ``agent.proposal``, ``agent.done``, ``agent.error``)
on the architecture channel, committed as they happen so the studio sees progress live.

Two launchers run it: in-process (``asyncio`` task, ``AGENTS_DURABLE=false``) or the Temporal
``AgentRunWorkflow`` (an activity per segment; a crashed worker's run continues from the LangGraph
checkpoint, and an interrupted run waits for the person's answer). The ticket travels to the
worker as JSON (``ticket_to_payload``). Cancellation is read from the run row, so a cancel in the
API reaches a run in any process.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import outbox
from app.core.events.models import OutboxEvent
from app.core.ids import IdPrefix, encode
from app.core.logging import get_logger
from app.modules.agents.application.tools import (
    LOG_TAIL_KEY,
    SANDBOX_TOOLS,
    RunCancelledError,
    ToolBox,
    ToolScope,
)
from app.modules.agents.domain.entities import AgentMessage, AgentRun, LlmCall, ToolCall
from app.modules.agents.domain.redaction import redact, redact_text
from app.modules.agents.domain.repositories import (
    AgentMessageRepository,
    AgentRunRepository,
    AgentSessionRepository,
    LlmCallRepository,
    ToolCallRepository,
)
from app.modules.agents.domain.value_objects import (
    AgentRunStatus,
    MessageRole,
    PolicyDecision,
    SessionStatus,
    ToolCallStatus,
)
from app.modules.agents.ports.outbound import (
    AgentOutcome,
    AgentRequest,
    AgentRuntime,
    JsonDict,
    ToolBackends,
)
from app.shared.audit import AuditAction, AuditEntry, AuditOutcome, AuditTrail
from app.shared.authz import ActorContext, Role
from app.shared.clock import utcnow
from app.shared.vocabulary import ActorRef, ActorType

log = get_logger(__name__)

AGGREGATE = "agent_session"
BRIEF_TEXT = 200
CANCEL_POLL_SECONDS = 1.0
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


@dataclass(slots=True)
class RunStores:
    sessions: AgentSessionRepository
    messages: AgentMessageRepository
    runs: AgentRunRepository
    tool_calls: ToolCallRepository
    backends: ToolBackends
    audit: AuditTrail
    llm_calls: LlmCallRepository | None = None


@dataclass(frozen=True, slots=True)
class RunTicket:
    """Everything a background run needs that is not in the database."""

    run_id: UUID
    requested_by: ActorContext  # the person; the agent proposes with their role, never more
    request: AgentRequest


def ticket_to_payload(ticket: RunTicket) -> JsonDict:
    """JSON for a Temporal workflow input (no secrets: ids, role, scopes, the request)."""
    person = ticket.requested_by
    request = ticket.request
    return {
        "runId": str(ticket.run_id),
        "actor": {
            "actor": person.actor.model_dump(mode="json"),
            "orgId": str(person.org_id),
            "orgSlug": person.org_slug,
            "role": person.role.value if person.role is not None else None,
            "scopes": sorted(person.scopes),
            "projectIds": [str(item) for item in person.project_ids]
            if person.project_ids is not None
            else None,
            "tokenId": str(person.token_id) if person.token_id else None,
        },
        "request": {
            "agent": request.agent,
            "text": request.text,
            "architecture": request.architecture,
            "history": [dict(turn) for turn in request.history],
            "context": dict(request.context),
            "resume": request.resume,
        },
    }


def _requirements_brief(report: JsonDict) -> JsonDict | None:
    """What the proposal was sized for (the person's choices), for the live proposal card."""
    known = report.get("requirements")
    if not isinstance(known, dict) or not known.get("labels"):
        return None
    return {
        "labels": list(known.get("labels") or [])[:8],
        "tier": (known.get("sizing") or {}).get("tier"),
        "assumed": bool(known.get("assumed")),
        "budgetFit": report.get("budgetFit"),
    }


def ticket_from_payload(payload: JsonDict, *, resume: JsonDict | None = None) -> RunTicket:
    actor = payload["actor"]
    request = payload["request"]
    run_id = UUID(payload["runId"])
    return RunTicket(
        run_id=run_id,
        requested_by=ActorContext(
            actor=ActorRef.model_validate(actor["actor"]),
            org_id=UUID(actor["orgId"]),
            org_slug=actor["orgSlug"],
            role=Role(actor["role"]) if actor.get("role") else None,
            scopes=frozenset(actor.get("scopes") or []),
            project_ids=[UUID(item) for item in actor["projectIds"]]
            if actor.get("projectIds") is not None
            else None,
            token_id=UUID(actor["tokenId"]) if actor.get("tokenId") else None,
        ),
        request=AgentRequest(
            agent=request["agent"],
            text=request["text"],
            architecture=request["architecture"],
            history=tuple(request.get("history") or ()),
            context=dict(request.get("context") or {}),
            run_id=str(run_id),
            resume=resume if resume is not None else request.get("resume"),
        ),
    )


#: Runs the person asked to cancel (checked before every tool call and token chunk).
_CANCELLED: set[UUID] = set()
_TASKS: set[asyncio.Task[str]] = set()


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
    _checked_at: float = 0.0
    _cancelled: bool = False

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
        if name in SANDBOX_TOOLS:
            # Recorded while it runs: a terminal ticket for its sandbox is checked against this row.
            await self.stores.tool_calls.insert(self._record(call_id, name, arguments))
        await self._event(
            "agent.tool_call",
            {"toolCallId": encode(IdPrefix.TOOL_CALL, call_id), "tool": name, "arguments": _brief(arguments)},
        )

    async def tool_progress(self, call_id: UUID, data: JsonDict) -> None:
        await self._event("agent.tool_progress", {"toolCallId": encode(IdPrefix.TOOL_CALL, call_id), **data})

    def _record(
        self,
        call_id: UUID,
        name: str,
        arguments: JsonDict,
        *,
        result: JsonDict | None = None,
        status: ToolCallStatus = ToolCallStatus.RUNNING,
        denied: bool = False,
        latency_ms: int | None = None,
    ) -> ToolCall:
        return ToolCall(
            id=call_id,
            org_id=self.run.org_id,
            session_id=self.run.session_id,
            run_id=self.run.id,
            actor=self.tool_actor,
            tool=name,
            args=arguments,
            result=result,
            status=status,
            policy_decision=PolicyDecision.DENY if denied else PolicyDecision.ALLOW,
            latency_ms=latency_ms,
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
        record = self._record(
            call_id,
            name,
            arguments,
            result=result,
            status=ToolCallStatus.DENIED if denied else (ToolCallStatus.OK if ok else ToolCallStatus.ERROR),
            denied=denied,
            latency_ms=latency_ms,
        )
        if name in SANDBOX_TOOLS and not denied:
            await self.stores.tool_calls.save(record)
        else:
            await self.stores.tool_calls.insert(record)
        log_tail = result.get(LOG_TAIL_KEY)
        payload: JsonDict = {
            "toolCallId": encode(IdPrefix.TOOL_CALL, call_id),
            "tool": name,
            "ok": ok,
            "denied": denied,
            "latencyMs": latency_ms,
            "summary": _brief({key: value for key, value in result.items() if key != LOG_TAIL_KEY}),
        }
        if isinstance(log_tail, str) and log_tail:
            payload[LOG_TAIL_KEY] = log_tail
        await self._event("agent.tool_result", payload)
        await self._pace()

    async def cancelled(self) -> bool:
        """In-process flag first; otherwise the run row (a cancel from another process), at most
        once per ``CANCEL_POLL_SECONDS``."""
        if self._cancelled or self.run.id in _CANCELLED:
            return True
        now = time.monotonic()
        if now - self._checked_at >= CANCEL_POLL_SECONDS:
            self._checked_at = now
            self._cancelled = await self.stores.runs.status_of(self.run.id) == AgentRunStatus.CANCELLED
        return self._cancelled

    async def event(self, event_type: str, payload: JsonDict) -> None:
        await self._event(event_type, payload)

    async def _event(self, event_type: str, payload: JsonDict) -> None:
        self.seq += 1
        await self.stores.runs.set_seq(self.run.id, self.seq)  # survives a retried activity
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
        sandbox_quota: int = 6,
    ) -> None:
        self._sandbox_quota = sandbox_quota
        self._runtime = runtime
        self._sessions = sessions
        self._stores = stores
        self._timeout = timeout_seconds
        self._delay = step_delay_ms / 1000

    async def run(self, ticket: RunTicket) -> str:
        """Execute one segment of a run; returns the run status it ended in (``interrupted`` when
        the agent asked the person and waits for ``resume``)."""
        try:
            async with self._sessions() as db:
                return await self._run(db, ticket)
        except Exception as exc:  # noqa: BLE001 - the run row is the failure surface
            log.warning("agents.run_crashed", run_id=str(ticket.run_id), error=str(exc))
            await self._mark_crashed(ticket, exc)
            return AgentRunStatus.FAILED.value
        finally:
            _CANCELLED.discard(ticket.run_id)

    async def _run(self, db: AsyncSession, ticket: RunTicket) -> str:  # noqa: PLR0912, PLR0915 - one linear story
        stores = self._stores(db)
        run = await stores.runs.get(ticket.run_id)
        if run is None or run.status != AgentRunStatus.RUNNING:
            return run.status.value if run is not None else AgentRunStatus.FAILED.value
        agent_session = await stores.sessions.get(run.session_id)
        if agent_session is None or agent_session.architecture_id is None:
            return AgentRunStatus.FAILED.value
        actor = agent_actor(ticket.requested_by, ticket.request.agent)
        channel = _Channel(
            db=db,
            stores=stores,
            run=run,
            architecture_id=agent_session.architecture_id,
            tool_actor=actor.actor,
            delay=self._delay,
            seq=run.last_seq,
        )
        tools = ToolBox(
            ToolScope(
                org_id=run.org_id,
                architecture_id=agent_session.architecture_id,
                architecture=ticket.request.architecture,
                agent_actor=actor,
                project_id=agent_session.project_id,
                proposal_key=f"agent-run:{run.id}",
                sandbox_quota=self._sandbox_quota,
            ),
            stores.backends,
            channel,
        )
        resuming = ticket.request.resume is not None
        await channel.node(
            "resume" if resuming else "start",
            agent=ticket.request.agent,
            detail={"runtime": self._runtime.name},
        )
        status, error = AgentRunStatus.SUCCEEDED, None
        outcome: AgentOutcome | None = None
        request = ticket.request
        if request.run_id is None:
            request = replace(request, run_id=str(run.id))
        try:
            outcome = await asyncio.wait_for(self._runtime.run(request, tools, channel), self._timeout)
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
        if outcome is not None and outcome.interrupt is not None and status == AgentRunStatus.SUCCEEDED:
            status = AgentRunStatus.INTERRUPTED

        if await stores.runs.status_of(run.id) == AgentRunStatus.CANCELLED:
            status = AgentRunStatus.CANCELLED  # cancelled from the API while finishing
        run.status = status
        run.error = error
        run.finished_at = None if status == AgentRunStatus.INTERRUPTED else utcnow()
        run.last_seq = channel.seq
        reply = outcome.reply if outcome is not None else ""
        if outcome is not None and status in {AgentRunStatus.SUCCEEDED, AgentRunStatus.INTERRUPTED}:
            run.proposal_id = UUID(outcome.proposal_id) if outcome.proposal_id else None
            run.report = redact(outcome.report)
            used_in = outcome.input_tokens or tools.result_bytes // 4
            used_out = outcome.output_tokens or len(reply) // 4
            run.input_tokens += used_in
            run.output_tokens += used_out
            run.cost_micros += outcome.cost_micros
            agent_session.tokens_used += used_in + used_out
            if stores.llm_calls is not None and outcome.llm_calls:
                await stores.llm_calls.insert_many([_llm_call(run, call) for call in outcome.llm_calls])
        if outcome is not None and outcome.interrupt is not None and status == AgentRunStatus.INTERRUPTED:
            # What the person is asked, so the resume API can check their choices against it.
            run.report = {**(run.report or {}), "interrupt": redact(outcome.interrupt)}
        await stores.runs.update(run)
        chosen = (outcome.report.get("requirements") if outcome is not None else None) or None
        if isinstance(chosen, dict) and chosen.get("answers") and not chosen.get("assumed"):
            # Answered once per session: later runs design to the same requirements.
            agent_session.state = {
                **agent_session.state,
                "requirements": {
                    key: chosen[key]
                    for key in ("answers", "labels", "questions", "note", "shift")
                    if key in chosen
                },
            }
        agent_session.status = (
            SessionStatus.WAITING if status == AgentRunStatus.INTERRUPTED else SessionStatus.ACTIVE
        )
        agent_session.updated_at = utcnow()
        await stores.sessions.update(agent_session)

        interrupt = (
            outcome.interrupt if outcome is not None and status == AgentRunStatus.INTERRUPTED else None
        )
        if status == AgentRunStatus.SUCCEEDED:
            text = reply
        elif interrupt is not None:
            text = (reply + "\n\n" + str(interrupt.get("prompt") or "")).strip()
        else:
            text = _failure_text(status, error, "".join(channel.reply))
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
                        **({"interrupt": interrupt} if interrupt is not None else {}),
                    }
                ),
            )
        )
        if interrupt is not None:
            await channel.event("agent.interrupt", {"interrupt": redact(interrupt)})
            await channel.event("agent.done", {"status": status.value, "proposalId": None})
            return status.value
        if run.proposal_id is not None:
            await channel.event(
                "agent.proposal",
                {
                    "proposalId": encode(IdPrefix.PROPOSAL, run.proposal_id),
                    "costDelta": (run.report or {}).get("cost"),
                    "title": (run.report or {}).get("title"),
                    "terraform": (run.report or {}).get("terraform"),
                    "requirements": _requirements_brief(run.report or {}),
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
                    "inputTokens": run.input_tokens,
                    "outputTokens": run.output_tokens,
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
        return status.value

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


def _llm_call(run: AgentRun, call: JsonDict) -> LlmCall:
    return LlmCall(
        org_id=run.org_id,
        run_id=run.id,
        agent=str(call.get("agent", ""))[:32],
        node=str(call.get("node", ""))[:64],
        model=str(call.get("model", ""))[:128],
        input_tokens=int(call.get("inputTokens", 0)),
        output_tokens=int(call.get("outputTokens", 0)),
        latency_ms=int(call.get("latencyMs", 0)),
        cost_micros=int(call.get("costMicros", 0)),
    )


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


__all__ = [
    "AgentRunner",
    "RunStores",
    "RunTicket",
    "agent_actor",
    "request_cancel",
    "start_in_process",
    "ticket_from_payload",
    "ticket_to_payload",
]

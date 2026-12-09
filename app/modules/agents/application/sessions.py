"""Agent sessions: start, send a message (starts a run), transcript, cancel, agent catalog.

The API commits; these methods only flush. ``send_message`` returns a ``RunTicket`` the route
hands to the runner after commit, so the background run always sees its own rows.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import idempotency as keys
from app.core.errors import ConflictError, ForbiddenError, NotFoundError, OctopodaError
from app.core.ids import IdPrefix, decode, encode
from app.modules.agents.application import requirements as reqs
from app.modules.agents.application.launcher import workflow_id
from app.modules.agents.application.runner import RunTicket, request_cancel
from app.modules.agents.application.tools import SANDBOX_TOOLS, TOOL_SPECS
from app.modules.agents.domain.entities import AgentMessage, AgentRun, AgentSession, ToolCall
from app.modules.agents.domain.redaction import redact
from app.modules.agents.domain.repositories import (
    AgentMessageRepository,
    AgentRunRepository,
    AgentSessionRepository,
    ToolCallRepository,
)
from app.modules.agents.domain.value_objects import (
    AgentKind,
    AgentRunStatus,
    MessageRole,
    SessionStatus,
    ToolCallStatus,
)
from app.modules.agents.ports.outbound import AgentRequest, AgentRuntime, AgentSpec, ToolSpec
from app.shared.authz import ActorContext, Role, Scope, role_at_least
from app.shared.clock import utcnow
from app.shared.pagination import CursorKey, clamp_limit, decode_cursor, encode_cursor

ERROR_FORBIDDEN = "OCTO_AGENT_403_FORBIDDEN"
ERROR_NOT_FOUND = "OCTO_AGENT_404_NOT_FOUND"
ERROR_BUSY = "OCTO_AGENT_409_RUN_ACTIVE"
ERROR_WAITING = "OCTO_AGENT_409_WAITING"
ERROR_NOT_WAITING = "OCTO_AGENT_409_NOT_INTERRUPTED"
ERROR_NO_SANDBOX = "OCTO_AGENT_409_NO_SANDBOX"
ERROR_IDEMPOTENCY = "OCTO_AGENT_409_IDEMPOTENCY_MISMATCH"
ERROR_INPUT = "OCTO_AGENT_422_INPUT"
ERROR_ANSWERS = "OCTO_AGENT_422_ANSWERS"
ERROR_CURSOR = "OCTO_AGENT_422_CURSOR"
MAX_TEXT = 8_000
HISTORY_TURNS = 12
TRANSCRIPT_LIMIT = 200
RUNS_LIMIT = 20


class AgentInputError(OctopodaError):
    status_code = 422
    code = ERROR_INPUT


@dataclass(frozen=True, slots=True)
class ArchitectureScope:
    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    slug: str
    region: str | None = None  # where it deploys (VPC endpoint names, AZs)


@dataclass(frozen=True, slots=True)
class SessionView:
    session: AgentSession
    messages: tuple[AgentMessage, ...]
    runs: tuple[AgentRun, ...]
    tool_calls: tuple[ToolCall, ...]


@dataclass(frozen=True, slots=True)
class SessionPage:
    data: tuple[AgentSession, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class RunView:
    run: AgentRun
    tool_calls: tuple[ToolCall, ...]


def require_use(actor: ActorContext) -> None:
    """Talking to an agent can end in a proposal, so it needs what proposing needs."""
    _require(actor, Role.ENGINEER, Scope.ARCH_PROPOSE, "use the agents")


def require_read(actor: ActorContext) -> None:
    _require(actor, Role.VIEWER, Scope.ARCH_READ, "read agent sessions")


def _require(actor: ActorContext, minimum: Role, scope: Scope, action: str) -> None:
    if actor.role is not None:
        if not role_at_least(actor.role, minimum):
            raise ForbiddenError(f"You need the {minimum.value} role to {action}", code=ERROR_FORBIDDEN)
        return
    if not actor.has_scope(scope):
        raise ForbiddenError(f"This token needs the {scope.value} scope to {action}", code=ERROR_FORBIDDEN)


def _visible(actor: ActorContext, project_id: UUID, what: str) -> None:
    if actor.project_ids is not None and project_id not in actor.project_ids:
        raise NotFoundError(f"{what} not found", code=ERROR_NOT_FOUND)


class AgentService:
    def __init__(
        self,
        db: AsyncSession,
        *,
        sessions: AgentSessionRepository,
        messages: AgentMessageRepository,
        runs: AgentRunRepository,
        tool_calls: ToolCallRepository,
        runtime: AgentRuntime,
        stale_after_seconds: float = 180.0,
        durable: bool = False,
    ) -> None:
        self._durable = durable
        self._stale_after = timedelta(seconds=stale_after_seconds)
        self._db = db
        self._sessions = sessions
        self._messages = messages
        self._runs = runs
        self._tool_calls = tool_calls
        self._runtime = runtime

    # -- catalog ----------------------------------------------------------------------------------

    def catalog(self) -> tuple[str, str, tuple[AgentSpec, ...], tuple[ToolSpec, ...]]:
        return self._runtime.name, self._runtime.model, self._runtime.agents(), TOOL_SPECS

    # -- sessions ---------------------------------------------------------------------------------

    async def start_session(
        self,
        actor: ActorContext,
        scope: ArchitectureScope,
        *,
        client: str = "studio",
        title: str | None = None,
    ) -> AgentSession:
        require_use(actor)
        _visible(actor, scope.project_id, "Project")
        agent_session = AgentSession(
            org_id=scope.org_id,
            project_id=scope.project_id,
            architecture_id=scope.architecture_id,
            user_id=_user_id(actor),
            client=client[:64],
            state={
                "title": (title or "").strip()[:200] or None,
                "architecture": scope.slug,
                **({"region": scope.region} if scope.region else {}),
            },
        )
        await self._sessions.insert(agent_session)
        return agent_session

    async def load_session(self, session_id: UUID) -> AgentSession | None:
        """Tenancy-free lookup for the composition root."""
        return await self._sessions.get(session_id)

    async def messages(self, session_id: UUID, *, limit: int) -> list[AgentMessage]:
        """Tenancy-free: the newest ``limit`` messages, oldest first (the composition root)."""
        return await self._messages.list_for_session(session_id, limit=limit)

    async def load_run(self, run_id: UUID) -> AgentRun | None:
        return await self._runs.get(run_id)

    async def view(self, actor: ActorContext, agent_session: AgentSession) -> SessionView:
        require_read(actor)
        _visible(actor, agent_session.project_id, "Session")
        runs = await self._runs.list_for_session(agent_session.id, limit=RUNS_LIMIT)
        return SessionView(
            session=agent_session,
            messages=tuple(await self._messages.list_for_session(agent_session.id, limit=TRANSCRIPT_LIMIT)),
            runs=tuple(runs),
            tool_calls=tuple(await self._tool_calls.list_for_runs([run.id for run in runs])),
        )

    async def list_sessions(
        self, actor: ActorContext, scope: ArchitectureScope, *, cursor: str | None, limit: int
    ) -> SessionPage:
        """The architecture's chats, newest first; the title is the one chosen when it started."""
        require_read(actor)
        _visible(actor, scope.project_id, "Project")
        page_size = clamp_limit(limit)
        rows = await self._sessions.find(
            scope.org_id,
            scope.project_id,
            scope.architecture_id,
            after=_cursor_key(cursor),
            limit=page_size + 1,
        )
        page, has_more = rows[:page_size], len(rows) > page_size
        next_cursor = (
            encode_cursor(page[-1].created_at, encode(IdPrefix.SESSION, page[-1].id))
            if has_more and page
            else None
        )
        return SessionPage(data=tuple(page), next_cursor=next_cursor)

    async def run_view(self, actor: ActorContext, agent_session: AgentSession, run: AgentRun) -> RunView:
        require_read(actor)
        _visible(actor, agent_session.project_id, "Run")
        return RunView(run=run, tool_calls=tuple(await self._tool_calls.list_for_runs([run.id])))

    async def sandbox_call(
        self, actor: ActorContext, agent_session: AgentSession, run: AgentRun, call_id: UUID
    ) -> ToolCall:
        """The sandbox check a viewer may watch: a ``sandbox_*`` call of this run, still running.

        A finished check's sandbox is already gone; its ``logTail`` replays from the run instead.
        """
        require_read(actor)
        _visible(actor, agent_session.project_id, "Run")
        call = await self._tool_calls.get(call_id)
        if call is None or call.run_id != run.id or call.org_id != run.org_id:
            raise NotFoundError("Tool call not found", code=ERROR_NOT_FOUND)
        if call.tool not in SANDBOX_TOOLS:
            raise ConflictError("This tool call has no sandbox", code=ERROR_NO_SANDBOX)
        if call.status is not ToolCallStatus.RUNNING:
            raise ConflictError("This check has finished; its output is in the run", code=ERROR_NO_SANDBOX)
        return call

    # -- messages / runs ----------------------------------------------------------------------------

    async def send_message(
        self,
        actor: ActorContext,
        agent_session: AgentSession,
        *,
        text: str,
        agent: str | None,
        context: dict[str, Any] | None,
        idempotency_key: str,
    ) -> tuple[AgentRun, RunTicket | None]:
        """Append the user turn and open a run. ``ticket`` is ``None`` on an idempotent replay."""
        require_use(actor)
        _visible(actor, agent_session.project_id, "Session")
        text = text.strip()
        if not text or len(text) > MAX_TEXT:
            raise AgentInputError(f"text must be 1..{MAX_TEXT} characters")
        kind = _agent(agent)
        if agent_session.status == SessionStatus.CLOSED:
            raise ConflictError("This session is closed", code=ERROR_BUSY)
        if agent_session.status == SessionStatus.WAITING:
            raise ConflictError(
                "The agent is waiting for your answer: resume or cancel the interrupted run",
                code=ERROR_WAITING,
            )
        clean_context = _context(context)
        scope = f"POST /v1/agent/sessions/{agent_session.id}/messages"
        request_hash = hashlib.sha256(
            json.dumps([text, kind, clean_context], sort_keys=True, default=str).encode()
        ).hexdigest()
        stored = await keys.get_response(
            self._db, org_id=agent_session.org_id, scope=scope, key=idempotency_key
        )
        if stored is not None:
            if stored.request_hash != request_hash:
                raise ConflictError(
                    "This Idempotency-Key was used for a different message", code=ERROR_IDEMPOTENCY
                )
            replayed = await self._runs.get(
                decode(str((stored.response or {}).get("runId")), IdPrefix.AGENT_RUN)
            )
            if replayed is not None:
                return replayed, None
        active = await self._runs.active_for_session(agent_session.id)
        if active is not None and utcnow() - active.started_at > self._stale_after:
            # The process that ran it is gone (restart/crash): close it visibly and move on.
            active.status = AgentRunStatus.FAILED
            active.error = {"code": "OCTO_AGENT_504_STALE", "message": "The run stopped without finishing"}
            active.finished_at = utcnow()
            await self._runs.update(active)
        elif active is not None:
            raise ConflictError("A run is already in progress in this session", code=ERROR_BUSY)

        history = await self._messages.list_for_session(agent_session.id, limit=HISTORY_TURNS)
        await self._messages.append(
            AgentMessage(
                org_id=agent_session.org_id,
                session_id=agent_session.id,
                seq=0,
                role=MessageRole.USER,
                content=redact({"text": text, "agent": kind, "context": clean_context}),
            )
        )
        run = AgentRun(
            org_id=agent_session.org_id,
            session_id=agent_session.id,
            agent=kind,
            model=self._runtime.model,
            status=AgentRunStatus.RUNNING,
        )
        if self._durable:
            run.workflow_id = workflow_id(run.id)
        await self._runs.insert(run)
        await keys.store_response(
            self._db,
            org_id=agent_session.org_id,
            scope=scope,
            key=idempotency_key,
            request_hash=request_hash,
            response={"runId": encode(IdPrefix.AGENT_RUN, run.id)},
        )
        agent_session.updated_at = utcnow()
        await self._sessions.update(agent_session)
        run_context = dict(clean_context)
        if isinstance(agent_session.state.get("requirements"), dict):
            run_context["requirements"] = agent_session.state["requirements"]  # answered earlier
        if agent_session.state.get("region"):
            run_context["region"] = agent_session.state["region"]
        ticket = RunTicket(
            run_id=run.id,
            requested_by=actor,
            request=AgentRequest(
                agent=kind,
                text=text,
                architecture=str(agent_session.state.get("architecture") or "architecture"),
                history=tuple(
                    {
                        "role": message.role.value,
                        "text": str(message.content.get("text", "")),
                        "agent": message.content.get("agent"),
                    }
                    for message in history
                ),
                context=run_context,
                run_id=str(run.id),
            ),
        )
        return run, ticket

    async def resume(
        self,
        actor: ActorContext,
        agent_session: AgentSession,
        run: AgentRun,
        *,
        answer: str | None,
        approve: bool | None,
        answers: dict[str, Any] | None = None,
        note: str | None = None,
    ) -> tuple[AgentRun, dict[str, Any]]:
        """Answer an interrupted run: a question, an approval, or the choices of a ``choices``
        interrupt (validated against the options it offered). Returns the run, running again,
        and the resume payload the launcher hands to the graph."""
        require_use(actor)
        _visible(actor, agent_session.project_id, "Run")
        if run.status != AgentRunStatus.INTERRUPTED:
            raise ConflictError("This run is not waiting for an answer", code=ERROR_NOT_WAITING)
        if answers is not None:
            payload, text = _choice_payload(dict((run.report or {}).get("interrupt") or {}), answers, note)
        else:
            text = (answer or "").strip()
            if len(text) > MAX_TEXT or (not text and approve is None):
                raise AgentInputError(f"Send an answer (1..{MAX_TEXT} characters) or approve")
            payload = {"answer": text}
            if approve is not None:
                payload["approve"] = approve
        await self._messages.append(
            AgentMessage(
                org_id=agent_session.org_id,
                session_id=agent_session.id,
                seq=0,
                role=MessageRole.USER,
                content=redact({"text": text or ("Approved" if approve else "Declined"), "resume": True}),
            )
        )
        run.status = AgentRunStatus.RUNNING
        await self._runs.update(run)
        agent_session.status = SessionStatus.ACTIVE
        agent_session.updated_at = utcnow()
        await self._sessions.update(agent_session)
        return run, payload

    async def cancel(self, actor: ActorContext, agent_session: AgentSession, run: AgentRun) -> AgentRun:
        require_use(actor)
        _visible(actor, agent_session.project_id, "Run")
        if run.status not in {AgentRunStatus.RUNNING, AgentRunStatus.INTERRUPTED}:
            return run
        waiting = run.status == AgentRunStatus.INTERRUPTED
        run.status = AgentRunStatus.CANCELLED
        run.finished_at = utcnow()
        await self._runs.update(run)
        if waiting and agent_session.status == SessionStatus.WAITING:
            agent_session.status = SessionStatus.ACTIVE
            agent_session.updated_at = utcnow()
            await self._sessions.update(agent_session)
        request_cancel(run.id)
        return run


def _choice_payload(
    pending: dict[str, Any], answers: dict[str, Any], note: str | None
) -> tuple[dict[str, Any], str]:
    if pending.get("kind") != "choices":
        raise AgentInputError("This question takes a text answer, not choices", code=ERROR_ANSWERS)
    try:
        clean = reqs.validate_answers(pending, answers)
    except reqs.AnswerError as exc:
        raise AgentInputError(str(exc), code=ERROR_ANSWERS, paths=["answers"]) from exc
    labels = reqs.answer_labels(pending, clean)
    extra = (note or "").strip()[:1000]
    payload: dict[str, Any] = {"answers": clean, "answer": "; ".join(labels)}
    if extra:
        payload["note"] = extra
    text = "\n".join([*labels, *([f"Note: {extra}"] if extra else [])]) or "Answered"
    return payload, text


def _cursor_key(cursor: str | None) -> CursorKey | None:
    if not cursor:
        return None
    try:
        created_at, public_id = decode_cursor(cursor)
        return created_at, decode(public_id, IdPrefix.SESSION)
    except ValueError as exc:
        raise OctopodaError("Malformed cursor", code=ERROR_CURSOR, status_code=422, paths=["cursor"]) from exc


def _agent(value: str | None) -> str:
    if value is None:
        return AgentKind.CHAT.value
    try:
        return AgentKind(value).value
    except ValueError as exc:
        raise AgentInputError(
            f"Unknown agent {value!r}", details={"agents": [kind.value for kind in AgentKind]}
        ) from exc


def _context(context: dict[str, Any] | None) -> dict[str, Any]:
    """Only known keys survive: ``proposalId`` (public ``prp_…``) for the reviewer and the
    assessor, ``onboarding`` (``{id}``) for a design from the bound repository."""
    if not context:
        return {}
    clean: dict[str, Any] = {}
    proposal = context.get("proposalId")
    if isinstance(proposal, str):
        try:
            clean["proposalId"] = str(decode(proposal, IdPrefix.PROPOSAL))
        except ValueError as exc:
            raise AgentInputError("context.proposalId must be a proposal id (prp_…)") from exc
    onboarding = context.get("onboarding")
    if onboarding is not None:
        # Repository onboarding (git_integration G2): design from the *bound* repository.
        if not isinstance(onboarding, dict) or not isinstance(onboarding.get("id"), str):
            raise AgentInputError("context.onboarding must be {id: 'onb_…'}")
        clean["onboarding"] = {"id": onboarding["id"][:64]}
    return clean


def _user_id(actor: ActorContext) -> UUID | None:
    try:
        return decode(actor.actor.id, IdPrefix.USER)
    except ValueError:
        return None


__all__ = [
    "ERROR_NO_SANDBOX",
    "AgentInputError",
    "AgentService",
    "ArchitectureScope",
    "RunView",
    "SessionPage",
    "SessionView",
    "require_read",
    "require_use",
]

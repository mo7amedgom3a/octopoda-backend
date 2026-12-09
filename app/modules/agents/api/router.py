"""Agent sessions over HTTP; the run streams on the architecture's WS channel (``agent.*``).

``POST …/messages`` returns ``202`` with the run; the runner starts after commit.
"""

from typing import Annotated

from fastapi import APIRouter, Header, Path, Query, status

from app.api.deps import (
    AgentRunContext,
    AgentSandboxTerminalDep,
    AgentServiceDep,
    AgentSessionContext,
    ArchitectureContext,
    PrincipalDep,
    ProjectContext,
    ProjectsServiceDep,
    RunLauncherDep,
)
from app.core.db.unit_of_work import WriteSession
from app.core.errors import NotFoundError
from app.core.ids import IdPrefix, decode
from app.modules.agents.api import schemas
from app.modules.agents.application.sessions import ERROR_NOT_FOUND, ArchitectureScope
from app.shared.pagination import DEFAULT_LIMIT, MAX_LIMIT

router = APIRouter(tags=["agents"])

IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=255)]
LimitParam = Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Page size")]


@router.get(
    "/agents",
    response_model=schemas.AgentCatalogOut,
    response_model_by_alias=True,
    summary="Available agents, their tools and the active agent runtime",
)
async def list_agents(_principal: PrincipalDep, service: AgentServiceDep) -> schemas.AgentCatalogOut:
    return schemas.AgentCatalogOut.of(*service.catalog())


@router.post(
    "/projects/{project}/agent/sessions",
    response_model=schemas.AgentSessionOut,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
    summary="Start an agent session on one architecture of the project (engineer+)",
)
async def start_session(
    ctx: ProjectContext,
    body: schemas.AgentStartSessionIn,
    service: AgentServiceDep,
    projects: ProjectsServiceDep,
    db: WriteSession,
) -> schemas.AgentSessionOut:
    try:
        architecture_id = decode(body.architecture_id, IdPrefix.ARCHITECTURE)
    except ValueError as exc:
        raise NotFoundError("Architecture not found", code=ERROR_NOT_FOUND) from exc
    found = await projects.load_architecture(architecture_id)
    if found is None or found.project.id != ctx.project.id:
        raise NotFoundError("Architecture not found", code=ERROR_NOT_FOUND)
    agent_session = await service.start_session(
        ctx.actor,
        ArchitectureScope(
            org_id=ctx.project.org_id,
            project_id=ctx.project.id,
            architecture_id=architecture_id,
            slug=found.architecture.slug,
            region=found.architecture.region,
        ),
        client=body.client,
        title=body.title,
    )
    await db.commit()
    return schemas.AgentSessionOut.of(agent_session)


@router.get(
    "/architectures/{architecture}/agent/sessions",
    response_model=schemas.AgentSessionPageOut,
    response_model_by_alias=True,
    summary="Chat sessions of one architecture, newest first",
)
async def list_agent_sessions(
    resolved: ArchitectureContext,
    service: AgentServiceDep,
    *,
    limit: LimitParam = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> schemas.AgentSessionPageOut:
    page = await service.list_sessions(
        resolved.actor,
        ArchitectureScope(
            org_id=resolved.project.org_id,
            project_id=resolved.project.id,
            architecture_id=resolved.architecture.id,
            slug=resolved.architecture.slug,
        ),
        cursor=cursor,
        limit=limit,
    )
    return schemas.AgentSessionPageOut(
        data=[schemas.AgentSessionOut.of(agent_session) for agent_session in page.data],
        next_cursor=page.next_cursor,
    )


@router.get(
    "/agent/sessions/{session}",
    response_model=schemas.AgentSessionDetailOut,
    response_model_by_alias=True,
    summary="Session, transcript (oldest first), recent runs with their tool calls",
)
async def get_session(ctx: AgentSessionContext, service: AgentServiceDep) -> schemas.AgentSessionDetailOut:
    view = await service.view(ctx.actor, ctx.session)
    return schemas.AgentSessionDetailOut(
        session=schemas.AgentSessionOut.of(view.session),
        messages=[schemas.AgentMessageOut.of(message) for message in view.messages],
        runs=[schemas.AgentRunOut.of(run, view.tool_calls) for run in view.runs],
    )


@router.post(
    "/agent/sessions/{session}/messages",
    response_model=schemas.AgentMessageAcceptedOut,
    response_model_by_alias=True,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Send a message; starts a run that streams agent.* events (engineer+; Idempotency-Key)",
)
async def send_message(  # noqa: PLR0917 - one parameter per HTTP input
    ctx: AgentSessionContext,
    body: schemas.AgentSendMessageIn,
    service: AgentServiceDep,
    launcher: RunLauncherDep,
    db: WriteSession,
    idempotency_key: IdempotencyKey,
) -> schemas.AgentMessageAcceptedOut:
    run, ticket = await service.send_message(
        ctx.actor,
        ctx.session,
        text=body.text,
        agent=body.agent,
        context=body.context,
        idempotency_key=idempotency_key,
    )
    await db.commit()
    if ticket is not None:
        await launcher.start(ticket)
    return schemas.AgentMessageAcceptedOut(
        run=schemas.AgentRunOut.of(run), stream_channel=schemas.AgentSessionOut.of(ctx.session).stream_channel
    )


@router.get(
    "/agent/runs/{run}",
    response_model=schemas.AgentRunOut,
    response_model_by_alias=True,
    summary="Run status, report, proposal and tool calls",
)
async def get_run(ctx: AgentRunContext, service: AgentServiceDep) -> schemas.AgentRunOut:
    view = await service.run_view(ctx.actor, ctx.session, ctx.run)
    return schemas.AgentRunOut.of(view.run, view.tool_calls)


@router.post(
    "/agent/runs/{run}/tool-calls/{call}/terminal-ticket",
    response_model=schemas.AgentTerminalTicketOut,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
    summary="A read-only terminal ticket for a running sandbox check of the run (reader+)",
)
async def create_tool_call_terminal_ticket(
    ctx: AgentRunContext,
    call: Annotated[str, Path(min_length=1, max_length=64, description="Tool call id (tc_…)")],
    service: AgentServiceDep,
    terminals: AgentSandboxTerminalDep,
) -> schemas.AgentTerminalTicketOut:
    """The browser watches the check's sandbox shell; the node never forwards its input.
    ``409`` when the check has finished (replay ``logTail``) or live terminals are unavailable."""
    try:
        call_id = decode(call, IdPrefix.TOOL_CALL)
    except ValueError as exc:
        raise NotFoundError("Tool call not found", code=ERROR_NOT_FOUND) from exc
    found = await service.sandbox_call(ctx.actor, ctx.session, ctx.run, call_id)
    return schemas.AgentTerminalTicketOut.of(terminals.view_ticket(ctx.actor, found.org_id, found.id))


@router.post(
    "/agent/runs/{run}/cancel",
    response_model=schemas.AgentRunOut,
    response_model_by_alias=True,
    summary="Cancel a running agent run (no proposal is created after cancel)",
)
async def cancel_run(
    ctx: AgentRunContext,
    service: AgentServiceDep,
    launcher: RunLauncherDep,
    db: WriteSession,
) -> schemas.AgentRunOut:
    run = await service.cancel(ctx.actor, ctx.session, ctx.run)
    await db.commit()
    await launcher.cancel(run.id)
    return schemas.AgentRunOut.of(run)


@router.post(
    "/agent/runs/{run}/resume",
    response_model=schemas.AgentRunOut,
    response_model_by_alias=True,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Answer an interrupted run (a question, an approval or choices); it continues streaming",
)
async def resume_run(
    ctx: AgentRunContext,
    body: schemas.AgentResumeIn,
    service: AgentServiceDep,
    launcher: RunLauncherDep,
    db: WriteSession,
) -> schemas.AgentRunOut:
    if not launcher.durable:
        await launcher.resume(ctx.run.id, {})  # raises: only durable runs can be resumed
    run, payload = await service.resume(
        ctx.actor,
        ctx.session,
        ctx.run,
        answer=body.answer,
        approve=body.approve,
        answers=body.answers,
        note=body.note,
    )
    await db.commit()
    await launcher.resume(run.id, payload)
    return schemas.AgentRunOut.of(run)

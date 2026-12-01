"""Agent sessions over HTTP; the run streams on the architecture's WS channel (``agent.*``).

``POST …/messages`` returns ``202`` with the run; the runner starts after commit.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    AgentRunContext,
    AgentRunnerDep,
    AgentServiceDep,
    AgentSessionContext,
    PrincipalDep,
    ProjectContext,
    ProjectsServiceDep,
)
from app.core.db.unit_of_work import get_write_session
from app.core.errors import NotFoundError
from app.core.ids import IdPrefix, decode
from app.modules.agents.api import schemas
from app.modules.agents.application.runner import start_in_process
from app.modules.agents.application.sessions import ERROR_NOT_FOUND, ArchitectureScope

router = APIRouter(tags=["agents"])

IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=255)]


@router.get(
    "/agents",
    response_model=schemas.AgentCatalogOut,
    response_model_by_alias=True,
    summary="Available agents, their tools and the active runtime (mock until LangGraph lands)",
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
    db: Annotated[AsyncSession, Depends(get_write_session)],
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
        ),
        client=body.client,
        title=body.title,
    )
    await db.commit()
    return schemas.AgentSessionOut.of(agent_session)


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
    runner: AgentRunnerDep,
    db: Annotated[AsyncSession, Depends(get_write_session)],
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
        start_in_process(runner, ticket)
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
    "/agent/runs/{run}/cancel",
    response_model=schemas.AgentRunOut,
    response_model_by_alias=True,
    summary="Cancel a running agent run (no proposal is created after cancel)",
)
async def cancel_run(
    ctx: AgentRunContext,
    service: AgentServiceDep,
    db: Annotated[AsyncSession, Depends(get_write_session)],
) -> schemas.AgentRunOut:
    run = await service.cancel(ctx.actor, ctx.session, ctx.run)
    await db.commit()
    return schemas.AgentRunOut.of(run)

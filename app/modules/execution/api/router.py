"""Sandbox workspace routes.

Handlers stay thin: resolve the caller (composition root), call one service method, map to the
response. Creation commits the PENDING row **before** starting the lifecycle workflow so the
workflow's first status write always finds it.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import ProjectContext, WorkspaceContext, WorkspaceServiceDep
from app.core.db.unit_of_work import get_write_session
from app.core.ids import IdPrefix, encode
from app.modules.execution.api import schemas
from app.modules.execution.application.services import public_id
from app.modules.execution.domain.entities import Workspace
from app.modules.execution.domain.value_objects import ImageKey

router = APIRouter(tags=["execution"])

IdempotencyKey = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
        description="Same key + same body replays the workspace; a different body is a 409",
    ),
]


def _out(workspace: Workspace) -> schemas.WorkspaceOut:
    error = schemas.WorkspaceErrorOut(**workspace.error) if workspace.error else None
    return schemas.WorkspaceOut(
        id=public_id(workspace.id),
        project_id=encode(IdPrefix.PROJECT, workspace.project_id),
        status=workspace.status.value,
        profile=workspace.profile.value,
        image=workspace.image_key.value,
        runtime=workspace.runtime,
        node_id=workspace.node_id,
        error=error,
        created_at=workspace.created_at,
        updated_at=workspace.updated_at,
        ready_at=workspace.ready_at,
        expires_at=workspace.expires_at,
        deleted_at=workspace.deleted_at,
    )


@router.post(
    "/projects/{project}/workspaces",
    response_model=schemas.WorkspaceOut,
    response_model_by_alias=True,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Provision a sandbox workspace (engineer+; Idempotency-Key required)",
)
async def create_workspace(
    ctx: ProjectContext,
    service: WorkspaceServiceDep,
    session: Annotated[AsyncSession, Depends(get_write_session)],
    idempotency_key: IdempotencyKey,
    body: schemas.CreateWorkspaceIn | None = None,
) -> schemas.WorkspaceOut:
    payload = body or schemas.CreateWorkspaceIn()
    workspace, _replayed = await service.create(
        ctx.actor,
        project_id=ctx.project.id,
        profile=payload.profile,
        image_key=ImageKey(payload.image),
        ttl_minutes=payload.ttl_minutes,
        idempotency_key=idempotency_key,
    )
    await session.commit()  # the workflow's first status write loads this row
    await service.launch(workspace)
    return _out(workspace)


@router.get(
    "/projects/{project}/workspaces",
    response_model=schemas.WorkspaceListOut,
    response_model_by_alias=True,
    summary="List the project's sandbox workspaces (newest first)",
)
async def list_workspaces(
    ctx: ProjectContext,
    service: WorkspaceServiceDep,
    include_deleted: Annotated[bool, Query(alias="includeDeleted")] = False,
) -> schemas.WorkspaceListOut:
    items = await service.list_for_project(ctx.actor, ctx.project.id, include_deleted=include_deleted)
    return schemas.WorkspaceListOut(items=[_out(w) for w in items])


@router.get(
    "/workspaces/{workspace}",
    response_model=schemas.WorkspaceOut,
    response_model_by_alias=True,
    summary="Get a sandbox workspace",
)
async def get_workspace(ctx: WorkspaceContext, service: WorkspaceServiceDep) -> schemas.WorkspaceOut:
    return _out(await service.load(ctx.actor, ctx.workspace.id))


@router.post(
    "/workspaces/{workspace}/stop",
    response_model=schemas.WorkspaceOut,
    response_model_by_alias=True,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Stop a ready workspace (files are kept)",
)
async def stop_workspace(ctx: WorkspaceContext, service: WorkspaceServiceDep) -> schemas.WorkspaceOut:
    return _out(await service.stop(ctx.actor, ctx.workspace.id))


@router.post(
    "/workspaces/{workspace}/start",
    response_model=schemas.WorkspaceOut,
    response_model_by_alias=True,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a stopped workspace",
)
async def start_workspace(ctx: WorkspaceContext, service: WorkspaceServiceDep) -> schemas.WorkspaceOut:
    return _out(await service.start(ctx.actor, ctx.workspace.id))


@router.delete(
    "/workspaces/{workspace}",
    response_model=schemas.WorkspaceOut,
    response_model_by_alias=True,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Delete a workspace (sandbox and files are destroyed)",
)
async def delete_workspace(ctx: WorkspaceContext, service: WorkspaceServiceDep) -> schemas.WorkspaceOut:
    return _out(await service.delete(ctx.actor, ctx.workspace.id))


@router.post(
    "/workspaces/{workspace}/terminal-ticket",
    response_model=schemas.TerminalTicketOut,
    response_model_by_alias=True,
    summary="Mint a single-use terminal ticket for the execution gateway (engineer+)",
)
async def create_terminal_ticket(
    ctx: WorkspaceContext, service: WorkspaceServiceDep
) -> schemas.TerminalTicketOut:
    view = await service.issue_terminal_ticket(ctx.actor, ctx.workspace.id)
    return schemas.TerminalTicketOut(
        ticket=view.ticket,
        workspace_id=view.workspace_id,
        path=view.path,
        url=view.url,
        protocol=view.protocol,
        expires_at=view.expires_at,
        ttl_seconds=view.ttl_seconds,
    )

"""Sandbox workspace routes.

Handlers stay thin: resolve the caller (composition root), call one service method, map to the
response. Creation commits the PENDING row **before** starting the lifecycle workflow so the
workflow's first status write always finds it.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Query, status

from app.api.deps import (
    ArchitectureContext,
    IdentityServiceDep,
    PrincipalDep,
    ProjectContext,
    ProjectsServiceDep,
    ResolvedArchitecture,
    WorkspaceContext,
    WorkspaceServiceDep,
    resolve_architecture_access,
)
from app.core.db.unit_of_work import WriteSession
from app.core.errors import NotFoundError
from app.core.ids import IdPrefix, decode, encode
from app.modules.execution.api import schemas
from app.modules.execution.application.services import InvalidRequestError, public_id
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
        architecture_id=encode(IdPrefix.ARCHITECTURE, workspace.architecture_id)
        if workspace.architecture_id
        else None,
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
    *,
    ctx: ProjectContext,
    service: WorkspaceServiceDep,
    session: WriteSession,
    idempotency_key: IdempotencyKey,
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    projects: ProjectsServiceDep,
    body: schemas.CreateWorkspaceIn | None = None,
) -> schemas.WorkspaceOut:
    payload = body or schemas.CreateWorkspaceIn()
    architecture_id: UUID | None = None
    if payload.architecture:
        resolved = await resolve_architecture_access(principal, identity, projects, payload.architecture)
        if resolved.architecture.project_id != ctx.project.id:
            raise InvalidRequestError("The architecture is not in this project")
        architecture_id = resolved.architecture.id
    workspace, _replayed = await service.create(
        ctx.actor,
        project_id=ctx.project.id,
        profile=payload.profile,
        image_key=ImageKey(payload.image),
        ttl_minutes=payload.ttl_minutes,
        idempotency_key=idempotency_key,
        architecture_id=architecture_id,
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
    "/architectures/{architecture}/workspace",
    response_model=schemas.WorkspaceOut,
    response_model_by_alias=True,
    summary="The caller's live sandbox for this architecture (404 when there is none)",
)
async def get_architecture_workspace(
    ctx: ArchitectureContext, service: WorkspaceServiceDep
) -> schemas.WorkspaceOut:
    found = await service.find_for_architecture(ctx.actor, ctx.architecture.id)
    if found is None:
        raise NotFoundError("No sandbox is open for this architecture", code="OCTO_EXEC_NOT_FOUND")
    return _out(found)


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


def _optional_id(value: str | None, prefix: IdPrefix, what: str) -> UUID | None:
    if not value:
        return None
    try:
        return decode(value, prefix)
    except ValueError as exc:
        raise NotFoundError(f"{what} not found", code="OCTO_EXEC_NOT_FOUND") from exc


@router.post(
    "/workspaces/{workspace}/files",
    response_model=schemas.FilesWrittenOut,
    response_model_by_alias=True,
    summary="Load Terraform: render an architecture into the sandbox (engineer+)",
)
async def write_workspace_files(
    *,
    ctx: WorkspaceContext,
    service: WorkspaceServiceDep,
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    projects: ProjectsServiceDep,
    body: schemas.WriteFilesIn,
) -> schemas.FilesWrittenOut:
    if body.version and body.proposal:
        raise InvalidRequestError("Give a version or a proposal, not both")
    reference = body.architecture or (
        encode(IdPrefix.ARCHITECTURE, ctx.workspace.architecture_id)
        if ctx.workspace.architecture_id
        else None
    )
    if reference is None:
        raise InvalidRequestError("This sandbox is not tied to an architecture; say which one")
    resolved: ResolvedArchitecture = await resolve_architecture_access(
        principal, identity, projects, reference
    )
    if resolved.architecture.project_id != ctx.workspace.project_id:
        raise InvalidRequestError("The architecture is not in this sandbox's project")
    written = await service.write_terraform(
        ctx.actor,
        ctx.workspace.id,
        architecture_id=resolved.architecture.id,
        architecture_name=resolved.architecture.name,
        version_id=_optional_id(body.version, IdPrefix.VERSION, "Version"),
        proposal_id=_optional_id(body.proposal, IdPrefix.PROPOSAL, "Proposal"),
    )
    return schemas.FilesWrittenOut(
        path=written.path, files=written.files, bytes=written.bytes, source=written.label
    )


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

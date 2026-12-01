"""Git integration routes (phase 1: mocked repository sources).

Bind a repository to an architecture, pull it ("sync") into a proposal + repository-scan evidence,
and read the PR-comment markdown the GitHub App will post in phase 2.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    ArchitectureContext,
    GitServiceDep,
    OrgContext,
    PrincipalDep,
    RangeCommentServiceDep,
    ResolvedArchitecture,
)
from app.core.db.unit_of_work import get_write_session
from app.core.ids import IdPrefix, decode
from app.modules.git_integration.api import schemas
from app.modules.git_integration.application.policy import not_found
from app.modules.git_integration.application.services import ArchitectureRef

router = APIRouter(tags=["git"])

IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=255)]


def _scope(ctx: ResolvedArchitecture) -> ArchitectureRef:
    return ArchitectureRef(
        org_id=ctx.project.org_id,
        project_id=ctx.project.id,
        architecture_id=ctx.architecture.id,
        slug=ctx.architecture.slug,
    )


def _sync_id(value: str) -> UUID:
    try:
        return decode(value, IdPrefix.JOB)
    except ValueError as exc:
        raise not_found("Sync") from exc


@router.get(
    "/git/sources",
    response_model=schemas.SourcesOut,
    response_model_by_alias=True,
    summary="Repositories each source can serve (phase 1: mock fixtures)",
)
async def list_sources(_principal: PrincipalDep, service: GitServiceDep) -> schemas.SourcesOut:
    return schemas.SourcesOut(providers=service.available())


@router.post(
    "/architectures/{architecture}/git/repository",
    response_model=schemas.RepositoryOut,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
    summary="Bind a repository to this architecture (admin)",
)
async def connect_repository(
    ctx: ArchitectureContext, body: schemas.ConnectIn, service: GitServiceDep
) -> schemas.RepositoryOut:
    repository = await service.connect(
        ctx.actor,
        _scope(ctx),
        provider=body.provider,
        full_name=body.full_name,
        branch=body.branch,
        root_path=body.root_path,
    )
    return schemas.RepositoryOut.of(repository)


@router.get(
    "/architectures/{architecture}/git/repository",
    response_model=schemas.RepositoryOut,
    response_model_by_alias=True,
    summary="The repository bound to this architecture",
)
async def get_repository(ctx: ArchitectureContext, service: GitServiceDep) -> schemas.RepositoryOut:
    return schemas.RepositoryOut.of(await service.binding(ctx.actor, _scope(ctx)))


@router.delete(
    "/architectures/{architecture}/git/repository",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Disconnect the repository (history is kept)",
)
async def disconnect_repository(ctx: ArchitectureContext, service: GitServiceDep) -> Response:
    await service.disconnect(ctx.actor, _scope(ctx))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/architectures/{architecture}/git/syncs",
    response_model=schemas.SyncOut,
    response_model_by_alias=True,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Pull the bound repository: scan + plan in the sandbox, import as a proposal (Idempotency-Key)",
)
async def start_sync(
    ctx: ArchitectureContext,
    body: schemas.StartSyncIn,
    service: GitServiceDep,
    session: Annotated[AsyncSession, Depends(get_write_session)],
    idempotency_key: IdempotencyKey,
) -> schemas.SyncOut:
    ci_sync, replayed = await service.start_sync(
        ctx.actor, _scope(ctx), branch=body.branch, idempotency_key=idempotency_key
    )
    await session.commit()  # the job loads the row in its own session
    if not replayed:
        service.enqueue(ci_sync)
    synced, repository = await service.get_sync(ctx.actor, ci_sync.id)
    return schemas.SyncOut.of(synced, repository)


@router.get(
    "/architectures/{architecture}/git/syncs",
    response_model=schemas.SyncPageOut,
    response_model_by_alias=True,
    summary="Sync history of the bound repository (newest first)",
)
async def list_syncs(
    ctx: ArchitectureContext,
    service: GitServiceDep,
    cursor: str | None = Query(default=None, max_length=128),
    limit: int | None = Query(default=None, ge=1, le=100),
) -> schemas.SyncPageOut:
    page = await service.list_syncs(ctx.actor, _scope(ctx), cursor=cursor, limit=limit)
    repository = await service.binding(ctx.actor, _scope(ctx)) if page.data else None
    return schemas.SyncPageOut(
        data=[schemas.SyncOut.of(item, repository) for item in page.data if repository is not None],
        next_cursor=page.next_cursor,
    )


@router.get(
    "/orgs/{org}/git/syncs/{sync}",
    response_model=schemas.SyncOut,
    response_model_by_alias=True,
    summary="One sync: status, steps, plan, import, findings, cost",
)
async def get_sync(ctx: OrgContext, sync: str, service: GitServiceDep) -> schemas.SyncOut:
    ci_sync, repository = await service.get_sync(ctx, _sync_id(sync))
    return schemas.SyncOut.of(ci_sync, repository)


@router.get(
    "/orgs/{org}/git/syncs/{sync}/comment",
    response_model=schemas.CommentOut,
    response_model_by_alias=True,
    summary="The PR-comment markdown for a finished sync (what the GitHub App will post)",
)
async def sync_comment(ctx: OrgContext, sync: str, service: GitServiceDep) -> schemas.CommentOut:
    return schemas.CommentOut(markdown=await service.comment(ctx, _sync_id(sync)))


@router.get(
    "/architectures/{architecture}/pr-comment",
    response_model=schemas.RangeCommentOut,
    response_model_by_alias=True,
    summary="PR comment between two versions: component/connection diff, findings delta, cost",
)
async def range_comment(
    ctx: ArchitectureContext,
    service: RangeCommentServiceDep,
    from_ref: Annotated[
        str, Query(alias="from", min_length=1, max_length=64, description="Older version: ver_…, 3 or v3")
    ],
    to_ref: Annotated[
        str, Query(alias="to", min_length=1, max_length=64, description="Newer version: ver_…, 5 or v5")
    ],
) -> schemas.RangeCommentOut:
    result = await service.render(
        ctx.actor,
        org_id=ctx.project.org_id,
        architecture_id=ctx.architecture.id,
        architecture=ctx.architecture.slug,
        from_ref=from_ref,
        to_ref=to_ref,
    )
    return schemas.RangeCommentOut(markdown=result.markdown, report=result.report)

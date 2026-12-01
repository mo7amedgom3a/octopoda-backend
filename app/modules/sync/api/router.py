"""Sync routes: project Sync Health, attempt history and the adapter registry."""

from fastapi import APIRouter, Query

from app.api.deps import PrincipalDep, ProjectContext, SyncServiceDep
from app.core.errors import NotFoundError
from app.modules.sync.api import schemas
from app.modules.sync.application.policy import ERROR_NOT_FOUND

router = APIRouter(tags=["sync"])


def _visible(ctx: ProjectContext) -> None:
    if ctx.actor.project_ids is not None and ctx.project.id not in ctx.actor.project_ids:
        raise NotFoundError("Project not found", code=ERROR_NOT_FOUND)


@router.get(
    "/projects/{project}/sync-health",
    response_model=schemas.ProjectHealthOut,
    response_model_by_alias=True,
    summary="Sync Health per adapter for a project (healthy/degraded/stale/error/idle)",
)
async def project_sync_health(ctx: ProjectContext, service: SyncServiceDep) -> schemas.ProjectHealthOut:
    _visible(ctx)
    return schemas.ProjectHealthOut.of(await service.health_for(ctx.actor, ctx.project.id))


@router.get(
    "/projects/{project}/sync-attempts",
    response_model=schemas.AttemptPageOut,
    response_model_by_alias=True,
    summary="Adapter attempt history for a project (newest first, cursor-paged)",
)
async def project_sync_attempts(
    ctx: ProjectContext,
    service: SyncServiceDep,
    component: str | None = Query(default=None, max_length=64),
    cursor: str | None = Query(default=None, max_length=128),
    limit: int | None = Query(default=None, ge=1, le=100),
) -> schemas.AttemptPageOut:
    _visible(ctx)
    page = await service.attempts(ctx.actor, ctx.project.id, component=component, cursor=cursor, limit=limit)
    return schemas.AttemptPageOut(
        data=[schemas.AttemptOut.of(a) for a in page.data], next_cursor=page.next_cursor
    )


@router.get(
    "/adapters",
    response_model=list[schemas.AdapterManifestOut],
    response_model_by_alias=True,
    summary="The adapter registry (manifests, including disabled ones)",
)
async def list_adapters(
    _principal: PrincipalDep, service: SyncServiceDep
) -> list[schemas.AdapterManifestOut]:
    return [schemas.AdapterManifestOut.of(manifest) for manifest in service.manifests()]

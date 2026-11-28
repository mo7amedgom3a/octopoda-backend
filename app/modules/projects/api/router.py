"""FastAPI APIRouter for the projects module (mounted under the API version prefix).

Collection scopes are nested (the org, then the project); a single resource is addressed flat,
because the row already carries its tenant and the composition root re-checks it (P1/P2).
"""

from typing import Annotated

from fastapi import APIRouter, Query, status

from app.api.deps import (
    ArchitectureContext,
    OrgContext,
    ProjectContext,
    ProjectsServiceDep,
)
from app.core.ids import IdPrefix, encode
from app.modules.projects.api.schemas import (
    ArchitectureOut,
    ArchitecturePageOut,
    CreateArchitectureIn,
    CreateProjectIn,
    ProjectOut,
    ProjectPageOut,
    UpdateArchitectureIn,
    UpdateProjectIn,
)
from app.modules.projects.domain.entities import Architecture, Project
from app.shared.pagination import DEFAULT_LIMIT, MAX_LIMIT

router = APIRouter(tags=["projects"])

LimitParam = Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Page size")]
IncludeArchivedParam = Annotated[bool, Query(alias="includeArchived")]


# --- projects --------------------------------------------------------------------------------


@router.get(
    "/orgs/{org}/projects",
    response_model=ProjectPageOut,
    response_model_by_alias=True,
    summary="List projects in an organization",
)
async def list_projects(
    ctx: OrgContext,
    service: ProjectsServiceDep,
    *,
    limit: LimitParam = DEFAULT_LIMIT,
    cursor: str | None = None,
    include_archived: IncludeArchivedParam = False,
) -> ProjectPageOut:
    page = await service.list_projects(ctx, cursor=cursor, limit=limit, include_archived=include_archived)
    return ProjectPageOut(
        data=[_project_out(project) for project in page.data],
        next_cursor=page.next_cursor,
    )


@router.post(
    "/orgs/{org}/projects",
    response_model=ProjectOut,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
    summary="Create a project (engineer or arch:write; slug derived from the name)",
)
async def create_project(body: CreateProjectIn, ctx: OrgContext, service: ProjectsServiceDep) -> ProjectOut:
    project = await service.create_project(ctx, name=body.name, slug=body.slug, description=body.description)
    return _project_out(project)


@router.get(
    "/projects/{project}",
    response_model=ProjectOut,
    response_model_by_alias=True,
    summary="Read one project (archived projects stay readable)",
)
async def get_project(resolved: ProjectContext, service: ProjectsServiceDep) -> ProjectOut:
    project = await service.get_project(resolved.actor, resolved.project)
    return _project_out(project)


@router.patch(
    "/projects/{project}",
    response_model=ProjectOut,
    response_model_by_alias=True,
    summary="Rename, re-describe, archive or restore a project",
)
async def update_project(
    body: UpdateProjectIn, resolved: ProjectContext, service: ProjectsServiceDep
) -> ProjectOut:
    project = await service.update_project(
        resolved.actor,
        resolved.project,
        name=body.name,
        description=body.description,
        archived=body.archived,
    )
    return _project_out(project)


# --- architectures ---------------------------------------------------------------------------


@router.get(
    "/projects/{project}/architectures",
    response_model=ArchitecturePageOut,
    response_model_by_alias=True,
    summary="List the architectures of a project",
)
async def list_architectures(
    resolved: ProjectContext,
    service: ProjectsServiceDep,
    *,
    limit: LimitParam = DEFAULT_LIMIT,
    cursor: str | None = None,
    include_archived: IncludeArchivedParam = False,
) -> ArchitecturePageOut:
    page = await service.list_architectures(
        resolved.actor,
        resolved.project,
        cursor=cursor,
        limit=limit,
        include_archived=include_archived,
    )
    return ArchitecturePageOut(
        data=[_architecture_out(architecture) for architecture in page.data],
        next_cursor=page.next_cursor,
    )


@router.post(
    "/projects/{project}/architectures",
    response_model=ArchitectureOut,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
    summary="Create an architecture (defaults to aws / me-central-1 / prod)",
)
async def create_architecture(
    body: CreateArchitectureIn, resolved: ProjectContext, service: ProjectsServiceDep
) -> ArchitectureOut:
    architecture = await service.create_architecture(
        resolved.actor,
        resolved.project,
        name=body.name,
        slug=body.slug,
        provider=body.provider,
        region=body.region,
        environment=body.environment,
        description=body.description,
    )
    return _architecture_out(architecture)


@router.get(
    "/architectures/{architecture}",
    response_model=ArchitectureOut,
    response_model_by_alias=True,
    summary="Read one architecture (archived architectures stay readable)",
)
async def get_architecture(resolved: ArchitectureContext, service: ProjectsServiceDep) -> ArchitectureOut:
    architecture = await service.get_architecture(resolved.actor, resolved.project, resolved.architecture)
    return _architecture_out(architecture)


@router.patch(
    "/architectures/{architecture}",
    response_model=ArchitectureOut,
    response_model_by_alias=True,
    summary="Rename, re-describe, relabel or archive an architecture (provider/region are fixed)",
)
async def update_architecture(
    body: UpdateArchitectureIn, resolved: ArchitectureContext, service: ProjectsServiceDep
) -> ArchitectureOut:
    architecture = await service.update_architecture(
        resolved.actor,
        resolved.project,
        resolved.architecture,
        name=body.name,
        description=body.description,
        environment=body.environment,
        archived=body.archived,
    )
    return _architecture_out(architecture)


# --- mappers ---------------------------------------------------------------------------------


def _project_out(project: Project) -> ProjectOut:
    return ProjectOut(
        id=encode(IdPrefix.PROJECT, project.id),
        org_id=encode(IdPrefix.ORGANIZATION, project.org_id),
        slug=project.slug,
        name=project.name,
        description=project.description,
        archived_at=project.archived_at,
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


def _architecture_out(architecture: Architecture) -> ArchitectureOut:
    return ArchitectureOut(
        id=encode(IdPrefix.ARCHITECTURE, architecture.id),
        project_id=encode(IdPrefix.PROJECT, architecture.project_id),
        slug=architecture.slug,
        name=architecture.name,
        provider=architecture.provider,
        region=architecture.region,
        environment=architecture.environment,
        description=architecture.description,
        archived_at=architecture.archived_at,
        created_at=architecture.created_at,
        updated_at=architecture.updated_at,
    )

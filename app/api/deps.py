"""Shared FastAPI dependencies: the auth chain, tenant scope and cross-module ports.

This is the **composition root** for the API — the one place that may import module internals and
wire them into the protocols other modules consume (the import contract only lets ``adapters/``
import another module's ``ports.inbound``, so providers are assembled here).

Auth chain:

    HTTPBearer → get_principal (401) → get_org_context (404 for a tenant you cannot see) → route

Flat resource routes (``/v1/projects/{project}``, ``/v1/architectures/{architecture}``) resolve in
two steps: load the row without a tenant filter, then ask identity whether the caller may see its
organization. An invisible row is a 404, exactly like an invisible org.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Path, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.db.session import get_session
from app.core.db.unit_of_work import get_write_session
from app.core.errors import NotFoundError, UnauthorizedError
from app.core.ids import IdPrefix, decode, encode
from app.modules.catalog.application.queries import KindQueries
from app.modules.catalog.infrastructure.repositories import SqlKindRepository
from app.modules.catalog.ports.inbound import CatalogPort
from app.modules.identity.application import policy
from app.modules.identity.application.services import IdentityService
from app.modules.identity.infrastructure.repositories import (
    SqlMembershipRepository,
    SqlOrganizationRepository,
    SqlTokenRepository,
    SqlUserRepository,
)
from app.modules.projects.application.policy import (
    ERROR_ARCHITECTURE_NOT_FOUND,
    ERROR_PROJECT_NOT_FOUND,
)
from app.modules.projects.application.services import ProjectsService
from app.modules.projects.domain.entities import Architecture, Project
from app.modules.projects.infrastructure.repositories import (
    SqlArchitectureRepository,
    SqlProjectRepository,
)
from app.shared.authz import ActorContext, Principal, Role

_bearer = HTTPBearer(
    auto_error=False, description="Development JWT (POST /v1/auth/dev-token) or an API token (oct_…)"
)


# --- module ports ----------------------------------------------------------------------------


def app_settings(request: Request) -> Settings:
    """The settings this application instance was built with (``create_app(settings=...)``)."""
    return request.app.state.settings  # type: ignore[no-any-return]


AppSettings = Annotated[Settings, Depends(app_settings)]


def get_catalog_port(
    session: Annotated[AsyncSession, Depends(get_session)], settings: AppSettings
) -> CatalogPort:
    """Catalog read access for other modules (warehouse, dsl, ui_schema, agents, mcp)."""
    return KindQueries(SqlKindRepository(session), settings.assets_cdn_base_url)


# --- identity --------------------------------------------------------------------------------


def get_identity_service(
    session: Annotated[AsyncSession, Depends(get_write_session)], settings: AppSettings
) -> IdentityService:
    """Identity opens a transactional session: authentication itself writes ``last_used_at``."""
    return IdentityService(
        session,
        settings,
        orgs=SqlOrganizationRepository(session),
        users=SqlUserRepository(session),
        memberships=SqlMembershipRepository(session),
        tokens=SqlTokenRepository(session),
    )


IdentityServiceDep = Annotated[IdentityService, Depends(get_identity_service)]


async def get_principal(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    service: IdentityServiceDep,
) -> Principal:
    """Resolve the bearer credential; every failure is a 401 with the same envelope."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise UnauthorizedError()
    return await service.authenticate(credentials.credentials)


PrincipalDep = Annotated[Principal, Depends(get_principal)]


async def get_org_context(
    org: Annotated[str, Path(min_length=1, max_length=64, description="Org public id or slug")],
    principal: PrincipalDep,
    service: IdentityServiceDep,
) -> ActorContext:
    """Resolve ``{org}`` from the path against the principal's memberships (404 if not visible)."""
    return await service.resolve_actor(principal, org)


OrgContext = Annotated[ActorContext, Depends(get_org_context)]


def require_role(minimum: Role) -> Callable[[ActorContext], Awaitable[ActorContext]]:
    """Dependency factory: require at least ``minimum`` in the resolved org."""

    async def _dependency(ctx: OrgContext) -> ActorContext:
        policy.require_role(ctx, minimum)
        return ctx

    return _dependency


AdminContext = Annotated[ActorContext, Depends(require_role(Role.ADMIN))]


# --- projects --------------------------------------------------------------------------------


def get_projects_service(
    session: Annotated[AsyncSession, Depends(get_write_session)],
) -> ProjectsService:
    """Projects shares the request's write session, and therefore identity's transaction (P15)."""
    return ProjectsService(
        session,
        projects=SqlProjectRepository(session),
        architectures=SqlArchitectureRepository(session),
    )


ProjectsServiceDep = Annotated[ProjectsService, Depends(get_projects_service)]


@dataclass(frozen=True, slots=True)
class ResolvedProject:
    """``{project}`` plus the caller, resolved against that project's organization."""

    actor: ActorContext
    project: Project


@dataclass(frozen=True, slots=True)
class ResolvedArchitecture:
    """``{architecture}`` plus its project and the caller, resolved against the project's org."""

    actor: ActorContext
    project: Project
    architecture: Architecture


ProjectPath = Annotated[str, Path(min_length=1, max_length=64, description="Project public id (prj_…)")]
ArchitecturePath = Annotated[
    str, Path(min_length=1, max_length=64, description="Architecture public id (arc_…)")
]


async def get_project_context(
    project: ProjectPath,
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    service: ProjectsServiceDep,
) -> ResolvedProject:
    """Load ``{project}`` unscoped, then prove the caller may see its org (404 either way)."""
    project_id = _decode_or_404(project, IdPrefix.PROJECT, ERROR_PROJECT_NOT_FOUND, "Project")
    found = await service.find_project(project_id)
    if found is None:
        raise NotFoundError("Project not found", code=ERROR_PROJECT_NOT_FOUND)
    actor = await _resolve_org_actor(
        identity, principal, found.org_id, error_code=ERROR_PROJECT_NOT_FOUND, what="Project"
    )
    return ResolvedProject(actor=actor, project=found)


async def get_architecture_context(
    architecture: ArchitecturePath,
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    service: ProjectsServiceDep,
) -> ResolvedArchitecture:
    """Load ``{architecture}`` and its project unscoped, then check the caller's tenancy."""
    architecture_id = _decode_or_404(
        architecture, IdPrefix.ARCHITECTURE, ERROR_ARCHITECTURE_NOT_FOUND, "Architecture"
    )
    found = await service.load_architecture(architecture_id)
    if found is None:
        raise NotFoundError("Architecture not found", code=ERROR_ARCHITECTURE_NOT_FOUND)
    actor = await _resolve_org_actor(
        identity,
        principal,
        found.project.org_id,
        error_code=ERROR_ARCHITECTURE_NOT_FOUND,
        what="Architecture",
    )
    return ResolvedArchitecture(actor=actor, project=found.project, architecture=found.architecture)


ProjectContext = Annotated[ResolvedProject, Depends(get_project_context)]
ArchitectureContext = Annotated[ResolvedArchitecture, Depends(get_architecture_context)]


def _decode_or_404(value: str, prefix: IdPrefix, error_code: str, what: str) -> UUID:
    """Public ids are opaque: a malformed one is a missing resource, not a validation error."""
    try:
        return decode(value, prefix)
    except ValueError as exc:
        raise NotFoundError(f"{what} not found", code=error_code) from exc


async def _resolve_org_actor(
    identity: IdentityService,
    principal: Principal,
    org_id: UUID,
    *,
    error_code: str,
    what: str,
) -> ActorContext:
    """Ask identity about the row's org; report *this* resource, never the org, on failure."""
    try:
        return await identity.resolve_actor(principal, encode(IdPrefix.ORGANIZATION, org_id))
    except NotFoundError as exc:
        raise NotFoundError(f"{what} not found", code=error_code) from exc

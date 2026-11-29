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

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Path, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.db.session import get_session, session_scope
from app.core.db.unit_of_work import get_write_session
from app.core.errors import NotFoundError, UnauthorizedError
from app.core.ids import IdPrefix, decode, encode
from app.core.temporal.client import get_temporal_client
from app.modules.catalog.application.queries import KindQueries
from app.modules.catalog.infrastructure.repositories import SqlKindRepository
from app.modules.catalog.ports.inbound import CatalogPort
from app.modules.cost.adapters.warehouse_adapter import WarehouseGraphAdapter
from app.modules.cost.application.ingest.service import PricingIngestService
from app.modules.cost.application.services import CostService
from app.modules.cost.infrastructure.repositories import SqlSkuRepository
from app.modules.cost.ports.outbound import PriceListSource
from app.modules.execution.application.dto import StatusUpdate
from app.modules.execution.application.policy import ERROR_NOT_FOUND as EXECUTION_NOT_FOUND
from app.modules.execution.application.services import StatusRecorder, WorkspaceService
from app.modules.execution.domain.entities import Workspace
from app.modules.execution.infrastructure.orchestrator import (
    Ed25519TicketSigner,
    TemporalWorkspaceOrchestrator,
)
from app.modules.execution.infrastructure.repositories import (
    SqlTerminalTicketRepository,
    SqlWorkspaceRepository,
)
from app.modules.identity.application import policy
from app.modules.identity.application.services import IdentityService
from app.modules.identity.infrastructure.repositories import (
    SqlMembershipRepository,
    SqlOrganizationRepository,
    SqlTokenRepository,
    SqlUserRepository,
)
from app.modules.layout.application.services import LayoutService
from app.modules.layout.infrastructure.repositories import SqlLayoutRepository
from app.modules.layout.ports.inbound import LayoutPort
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
from app.modules.projects.ports.inbound import ProjectsFacade
from app.modules.terraform.adapters.catalog_adapter import CatalogKindAdapter
from app.modules.terraform.adapters.versions_adapter import VersionsSnapshotAdapter
from app.modules.terraform.adapters.warehouse_adapter import WarehouseAdapter
from app.modules.terraform.application.export_runner import ExportRunner
from app.modules.terraform.application.exporter import TerraformExporter
from app.modules.terraform.application.policy import ERROR_NOT_FOUND as TERRAFORM_NOT_FOUND
from app.modules.terraform.application.runner import ImportRunner
from app.modules.terraform.application.services import ExportService, ImportService
from app.modules.terraform.domain.entities import ExportJob, ImportJob
from app.modules.terraform.infrastructure.artifacts import ArtifactStoreAdapter
from app.modules.terraform.infrastructure.repositories import (
    SqlExportJobRepository,
    SqlImportJobRepository,
)
from app.modules.terraform.ports.inbound import TerraformPort
from app.modules.terraform.ports.outbound import VersionSnapshots
from app.modules.ui_schema.adapters.catalog_adapter import CatalogKindReader
from app.modules.ui_schema.adapters.layout_adapter import LayoutReaderAdapter
from app.modules.ui_schema.adapters.warehouse_adapter import WarehouseGraphReader
from app.modules.ui_schema.application.services import ViewService
from app.modules.versions.adapters.warehouse_adapter import WarehouseReaderAdapter
from app.modules.versions.application.services import VersionRecorder, VersionsService
from app.modules.versions.infrastructure.repositories import SqlVersionRepository
from app.modules.versions.ports.inbound import VersionsPort as VersionsInbound
from app.modules.warehouse.adapters.catalog_adapter import CatalogKindLookupAdapter
from app.modules.warehouse.adapters.projects_adapter import ProjectsScopeAdapter
from app.modules.warehouse.adapters.versions_adapter import VersionsRecorder
from app.modules.warehouse.application.queries import WarehouseQueries
from app.modules.warehouse.application.services import ChangeSetService
from app.modules.warehouse.application.validation import ChangeSetValidator
from app.modules.warehouse.domain.change_set.codes import ERROR_NOT_FOUND as WAREHOUSE_NOT_FOUND
from app.modules.warehouse.domain.entities import ChangeSet, Proposal
from app.modules.warehouse.infrastructure.repositories import (
    SqlChangeSetRepository,
    SqlConflictRepository,
    SqlGraphRepository,
    SqlProposalRepository,
    SqlProvenanceRepository,
)
from app.modules.warehouse.ports.inbound import WarehousePort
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


async def resolve_architecture_access(
    principal: Principal,
    identity: IdentityService,
    service: ProjectsService,
    architecture: str,
) -> ResolvedArchitecture:
    """Load an architecture unscoped, then prove the caller may see its org (404 either way).

    Shared by the path dependency and by routes that receive the id in a body (the WebSocket
    ticket), so tenancy is proven once, in one place.
    """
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


async def get_architecture_context(
    architecture: ArchitecturePath,
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    service: ProjectsServiceDep,
) -> ResolvedArchitecture:
    """The path-shaped form of :func:`resolve_architecture_access`."""
    return await resolve_architecture_access(principal, identity, service, architecture)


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


# --- warehouse ---------------------------------------------------------------------------------


def get_projects_facade(service: ProjectsServiceDep) -> ProjectsFacade:
    """Projects' inbound port, for modules that must not import its internals (warehouse.propose)."""
    return service


def get_warehouse_validator(
    session: Annotated[AsyncSession, Depends(get_write_session)],
    catalog: Annotated[CatalogPort, Depends(get_catalog_port)],
) -> ChangeSetValidator:
    """One validator per request: it caches the catalog and reads the live graph."""
    return ChangeSetValidator(SqlGraphRepository(session), CatalogKindLookupAdapter(catalog))


WarehouseValidatorDep = Annotated[ChangeSetValidator, Depends(get_warehouse_validator)]


def get_versions_port(
    session: Annotated[AsyncSession, Depends(get_write_session)],
) -> VersionsInbound:
    """Versions' inbound port: the warehouse freezes a version inside its apply transaction."""
    return VersionRecorder(SqlVersionRepository(session))


VersionsInboundDep = Annotated[VersionsInbound, Depends(get_versions_port)]


def get_warehouse_service(
    session: Annotated[AsyncSession, Depends(get_write_session)],
    validator: WarehouseValidatorDep,
    versions: VersionsInboundDep,
) -> ChangeSetService:
    """Warehouse shares the request's write session, so graph writes commit with everything else."""
    return ChangeSetService(
        session,
        graph=SqlGraphRepository(session),
        change_sets=SqlChangeSetRepository(session),
        provenance=SqlProvenanceRepository(session),
        proposals=SqlProposalRepository(session),
        conflicts=SqlConflictRepository(session),
        validator=validator,
        versions=VersionsRecorder(versions),
    )


WarehouseServiceDep = Annotated[ChangeSetService, Depends(get_warehouse_service)]


def get_warehouse_port(
    session: Annotated[AsyncSession, Depends(get_write_session)],
    validator: WarehouseValidatorDep,
    service: WarehouseServiceDep,
    projects: Annotated[ProjectsFacade, Depends(get_projects_facade)],
) -> WarehousePort:
    """The read/propose switch other modules use instead of touching warehouse tables."""
    return WarehouseQueries(
        SqlGraphRepository(session),
        validator,
        service,
        ProjectsScopeAdapter(projects),
        SqlProposalRepository(session),
    )


WarehousePortDep = Annotated[WarehousePort, Depends(get_warehouse_port)]


# --- cost --------------------------------------------------------------------------------------


def get_cost_service(session: Annotated[AsyncSession, Depends(get_session)]) -> CostService:
    """Estimates over a plain service list: prices only, no graph access."""
    return CostService(SqlSkuRepository(session))


CostServiceDep = Annotated[CostService, Depends(get_cost_service)]


def get_architecture_cost_service(
    session: Annotated[AsyncSession, Depends(get_session)], warehouse: WarehousePortDep
) -> CostService:
    """Estimates over a stored architecture: prices + the warehouse graph."""
    return CostService(SqlSkuRepository(session), WarehouseGraphAdapter(warehouse))


ArchitectureCostServiceDep = Annotated[CostService, Depends(get_architecture_cost_service)]


@asynccontextmanager
async def _sku_repository_scope() -> AsyncIterator[SqlSkuRepository]:
    """A short-lived session for one ingest step; commits when the block exits cleanly."""
    async with session_scope() as session:
        yield SqlSkuRepository(session)
        await session.commit()


def build_pricing_ingest_service(source: PriceListSource) -> PricingIngestService:
    """Pricing ingestion for the worker activity and the CLI (needs ``init_engine`` first)."""
    return PricingIngestService(source, _sku_repository_scope)


def build_cost_service(session: AsyncSession, settings: Settings) -> CostService:
    """The cost service wired without FastAPI (seed script, worker activities)."""
    return CostService(
        SqlSkuRepository(session), WarehouseGraphAdapter(build_warehouse_port(session, settings))
    )


def get_versions_service(
    session: Annotated[AsyncSession, Depends(get_write_session)],
    warehouse: WarehousePortDep,
) -> VersionsService:
    """Versions reads the graph and proposes a restore through the warehouse port."""
    return VersionsService(SqlVersionRepository(session), WarehouseReaderAdapter(warehouse))


VersionsServiceDep = Annotated[VersionsService, Depends(get_versions_service)]


# --- layout ------------------------------------------------------------------------------------


def get_layout_service(
    session: Annotated[AsyncSession, Depends(get_write_session)],
) -> LayoutService:
    return LayoutService(session, SqlLayoutRepository(session))


LayoutServiceDep = Annotated[LayoutService, Depends(get_layout_service)]


def get_layout_port(service: LayoutServiceDep) -> LayoutPort:
    """The shared layout, for ``ui_schema`` (the service implements the port structurally)."""
    return service


LayoutPortDep = Annotated[LayoutPort, Depends(get_layout_port)]


# --- ui_schema ---------------------------------------------------------------------------------


def get_view_service(
    warehouse: WarehousePortDep,
    catalog: Annotated[CatalogPort, Depends(get_catalog_port)],
    layouts: LayoutPortDep,
) -> ViewService:
    return ViewService(
        WarehouseGraphReader(warehouse),
        CatalogKindReader(catalog),
        LayoutReaderAdapter(layouts),
    )


ViewServiceDep = Annotated[ViewService, Depends(get_view_service)]


@dataclass(frozen=True, slots=True)
class ResolvedChangeSet:
    """``{change_set}`` plus the caller, resolved against that change set's organization."""

    actor: ActorContext
    change_set: ChangeSet


@dataclass(frozen=True, slots=True)
class ResolvedProposal:
    """``{proposal}`` plus the caller, resolved against that proposal's organization."""

    actor: ActorContext
    proposal: Proposal


ChangeSetPath = Annotated[str, Path(min_length=1, max_length=64, description="Change-set public id (cs_…)")]
ProposalPath = Annotated[str, Path(min_length=1, max_length=64, description="Proposal public id (prp_…)")]


async def get_change_set_context(
    change_set: ChangeSetPath,
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    session: Annotated[AsyncSession, Depends(get_write_session)],
) -> ResolvedChangeSet:
    """Load ``{change_set}`` unscoped, then prove the caller may see its org (404 either way)."""
    change_set_id = _decode_or_404(change_set, IdPrefix.CHANGE_SET, WAREHOUSE_NOT_FOUND, "Change set")
    found = await SqlChangeSetRepository(session).get(change_set_id)
    if found is None:
        raise NotFoundError("Change set not found", code=WAREHOUSE_NOT_FOUND)
    actor = await _resolve_org_actor(
        identity,
        principal,
        found.org_id,
        error_code=WAREHOUSE_NOT_FOUND,
        what="Change set",
    )
    return ResolvedChangeSet(actor=actor, change_set=found)


ChangeSetContext = Annotated[ResolvedChangeSet, Depends(get_change_set_context)]


async def get_proposal_context(
    proposal: ProposalPath,
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    session: Annotated[AsyncSession, Depends(get_write_session)],
) -> ResolvedProposal:
    """Load ``{proposal}`` unscoped, then prove the caller may see its org (404 either way)."""
    proposal_id = _decode_or_404(proposal, IdPrefix.PROPOSAL, WAREHOUSE_NOT_FOUND, "Proposal")
    found = await SqlProposalRepository(session).get(proposal_id)
    if found is None:
        raise NotFoundError("Proposal not found", code=WAREHOUSE_NOT_FOUND)
    actor = await _resolve_org_actor(
        identity,
        principal,
        found.org_id,
        error_code=WAREHOUSE_NOT_FOUND,
        what="Proposal",
    )
    return ResolvedProposal(actor=actor, proposal=found)


ProposalContext = Annotated[ResolvedProposal, Depends(get_proposal_context)]


# --- terraform -----------------------------------------------------------------------------------


def build_catalog_port(session: AsyncSession, settings: Settings) -> CatalogPort:
    """A plain factory for callers that own a session (the terraform runner, the worker)."""
    return KindQueries(SqlKindRepository(session), settings.assets_cdn_base_url)


def build_warehouse_port(session: AsyncSession, settings: Settings) -> WarehousePort:
    """The warehouse port wired without FastAPI, for the import runner's own session."""
    catalog = build_catalog_port(session, settings)
    validator = ChangeSetValidator(SqlGraphRepository(session), CatalogKindLookupAdapter(catalog))
    projects = ProjectsService(
        session,
        projects=SqlProjectRepository(session),
        architectures=SqlArchitectureRepository(session),
    )
    service = ChangeSetService(
        session,
        graph=SqlGraphRepository(session),
        change_sets=SqlChangeSetRepository(session),
        provenance=SqlProvenanceRepository(session),
        proposals=SqlProposalRepository(session),
        conflicts=SqlConflictRepository(session),
        validator=validator,
        versions=VersionsRecorder(VersionRecorder(SqlVersionRepository(session))),
    )
    return WarehouseQueries(
        SqlGraphRepository(session),
        validator,
        service,
        ProjectsScopeAdapter(projects),
        SqlProposalRepository(session),
    )


def build_warehouse_adapter(session: AsyncSession, settings: Settings) -> WarehouseAdapter:
    return WarehouseAdapter(build_warehouse_port(session, settings))


def get_warehouse_adapter(
    session: Annotated[AsyncSession, Depends(get_write_session)],
    settings: AppSettings,
) -> WarehouseAdapter:
    return build_warehouse_adapter(session, settings)


WarehouseAdapterDep = Annotated[WarehouseAdapter, Depends(get_warehouse_adapter)]


def build_import_runner(settings: Settings) -> ImportRunner:
    """The job body: one runner, used by the in-process task and by the Temporal activity."""
    return ImportRunner(
        kinds=lambda session: CatalogKindAdapter(build_catalog_port(session, settings)),
        warehouse=lambda session: build_warehouse_adapter(session, settings),
        jobs=SqlImportJobRepository,
        artifacts=ArtifactStoreAdapter(settings),
    )


def get_import_runner(settings: AppSettings) -> ImportRunner:
    return build_import_runner(settings)


def get_import_service(
    session: Annotated[AsyncSession, Depends(get_write_session)],
    runner: Annotated[ImportRunner, Depends(get_import_runner)],
    settings: AppSettings,
    warehouse: WarehouseAdapterDep,
) -> ImportService:
    return ImportService(
        session,
        SqlImportJobRepository(session),
        runner=runner,
        artifacts=ArtifactStoreAdapter(settings),
        settings=settings,
        warehouse=warehouse,
    )


ImportServiceDep = Annotated[ImportService, Depends(get_import_service)]


@dataclass(frozen=True, slots=True)
class ResolvedImport:
    """``{import}`` plus the caller, resolved against that job's organization."""

    actor: ActorContext
    job: ImportJob


async def get_import_context(
    import_id: Annotated[str, Path(min_length=1, max_length=64, description="Import public id (imp_…)")],
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    session: Annotated[AsyncSession, Depends(get_write_session)],
) -> ResolvedImport:
    """Load the job unscoped, then prove the caller may see its org (404 either way)."""
    job_id = _decode_or_404(import_id, IdPrefix.IMPORT, TERRAFORM_NOT_FOUND, "Import job")
    job = await SqlImportJobRepository(session).get(job_id)
    if job is None:
        raise NotFoundError("Import job not found", code=TERRAFORM_NOT_FOUND)
    actor = await _resolve_org_actor(
        identity, principal, job.org_id, error_code=TERRAFORM_NOT_FOUND, what="Import job"
    )
    return ResolvedImport(actor=actor, job=job)


ImportContext = Annotated[ResolvedImport, Depends(get_import_context)]


def get_version_snapshots(
    session: Annotated[AsyncSession, Depends(get_write_session)],
    warehouse: WarehousePortDep,
) -> VersionSnapshots:
    """A version with its documents resolved; the exporter never reads the live graph."""
    return VersionsSnapshotAdapter(
        VersionsService(SqlVersionRepository(session), WarehouseReaderAdapter(warehouse))
    )


VersionSnapshotsDep = Annotated[VersionSnapshots, Depends(get_version_snapshots)]


def get_terraform_port(
    snapshots: VersionSnapshotsDep,
    catalog: Annotated[CatalogPort, Depends(get_catalog_port)],
) -> TerraformPort:
    """The render facade `evidence` consumes (no job, no artifact, no HTTP)."""
    return TerraformExporter(snapshots, CatalogKindAdapter(catalog))


TerraformPortDep = Annotated[TerraformPort, Depends(get_terraform_port)]


def build_export_runner(settings: Settings) -> ExportRunner:
    return ExportRunner(
        snapshots=lambda session: VersionsSnapshotAdapter(
            VersionsService(
                SqlVersionRepository(session), WarehouseReaderAdapter(build_warehouse_port(session, settings))
            )
        ),
        kinds=lambda session: CatalogKindAdapter(build_catalog_port(session, settings)),
        jobs=SqlExportJobRepository,
        artifacts=ArtifactStoreAdapter(settings),
        settings=settings,
    )


def get_export_runner(settings: AppSettings) -> ExportRunner:
    return build_export_runner(settings)


def get_export_service(
    session: Annotated[AsyncSession, Depends(get_write_session)],
    snapshots: VersionSnapshotsDep,
    runner: Annotated[ExportRunner, Depends(get_export_runner)],
    settings: AppSettings,
) -> ExportService:
    return ExportService(
        session,
        SqlExportJobRepository(session),
        snapshots=snapshots,
        artifacts=ArtifactStoreAdapter(settings),
        settings=settings,
        runner=runner,
    )


ExportServiceDep = Annotated[ExportService, Depends(get_export_service)]


@dataclass(frozen=True, slots=True)
class ResolvedExport:
    """``{export}`` plus the caller, resolved against that job's organization."""

    actor: ActorContext
    job: ExportJob


async def get_export_context(
    export_id: Annotated[str, Path(min_length=1, max_length=64, description="Export public id (exp_…)")],
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    session: Annotated[AsyncSession, Depends(get_write_session)],
) -> ResolvedExport:
    job_id = _decode_or_404(export_id, IdPrefix.EXPORT, TERRAFORM_NOT_FOUND, "Export job")
    job = await SqlExportJobRepository(session).get(job_id)
    if job is None:
        raise NotFoundError("Export job not found", code=TERRAFORM_NOT_FOUND)
    actor = await _resolve_org_actor(
        identity, principal, job.org_id, error_code=TERRAFORM_NOT_FOUND, what="Export job"
    )
    return ResolvedExport(actor=actor, job=job)


ExportContext = Annotated[ResolvedExport, Depends(get_export_context)]


# --- execution (sandboxes) -----------------------------------------------------------------------

_ticket_signer: Ed25519TicketSigner | None = None


def _get_ticket_signer(settings: Settings) -> Ed25519TicketSigner:
    """One signer per process: the private key is read once."""
    global _ticket_signer
    if _ticket_signer is None:
        _ticket_signer = Ed25519TicketSigner(settings)
    return _ticket_signer


def get_workspace_service(
    session: Annotated[AsyncSession, Depends(get_write_session)],
    settings: AppSettings,
) -> WorkspaceService:
    client = get_temporal_client()
    return WorkspaceService(
        SqlWorkspaceRepository(session),
        SqlTerminalTicketRepository(session),
        orchestrator=TemporalWorkspaceOrchestrator(client, settings) if client is not None else None,
        signer=_get_ticket_signer(settings),
        settings=settings,
    )


WorkspaceServiceDep = Annotated[WorkspaceService, Depends(get_workspace_service)]


@dataclass(frozen=True, slots=True)
class ResolvedWorkspace:
    """``{workspace}`` plus the caller, resolved against the workspace's organization."""

    actor: ActorContext
    workspace: Workspace


async def get_workspace_context(
    workspace: Annotated[str, Path(min_length=1, max_length=64, description="Workspace public id (ws_…)")],
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    session: Annotated[AsyncSession, Depends(get_write_session)],
) -> ResolvedWorkspace:
    """Load the workspace unscoped, then prove the caller may see its org (404 either way)."""
    workspace_id = _decode_or_404(workspace, IdPrefix.WORKSPACE, EXECUTION_NOT_FOUND, "Workspace")
    found = await SqlWorkspaceRepository(session).get(workspace_id)
    if found is None:
        raise NotFoundError("Workspace not found", code=EXECUTION_NOT_FOUND)
    actor = await _resolve_org_actor(
        identity, principal, found.org_id, error_code=EXECUTION_NOT_FOUND, what="Workspace"
    )
    return ResolvedWorkspace(actor=actor, workspace=found)


WorkspaceContext = Annotated[ResolvedWorkspace, Depends(get_workspace_context)]


async def record_workspace_status(update: StatusUpdate) -> bool:
    """Lifecycle workflow status write, in its own short transaction (worker activity)."""
    async with session_scope() as session:
        changed = await StatusRecorder(SqlWorkspaceRepository(session)).apply(update)
        await session.commit()
        return changed

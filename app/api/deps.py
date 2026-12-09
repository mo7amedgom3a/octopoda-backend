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
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Path, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache.redis import get_redis
from app.core.config import Settings, get_settings
from app.core.db import idempotency as idempotency_keys
from app.core.db.session import get_session, session_scope
from app.core.db.unit_of_work import WriteSession
from app.core.errors import NotFoundError, UnauthorizedError
from app.core.ids import IdPrefix, decode, encode
from app.core.temporal.client import get_temporal_client
from app.modules.agents.adapters.bound_repository_adapter import GitBoundRepository
from app.modules.agents.adapters.catalog_adapter import CatalogKindsBackend
from app.modules.agents.adapters.dsl_adapter import DslToolBackend
from app.modules.agents.adapters.evidence_adapter import EvidenceToolBackend
from app.modules.agents.adapters.repo_thinker_adapter import ModelRepoThinkers
from app.modules.agents.adapters.repo_workspace_adapter import EvidenceRepoWorkspaces
from app.modules.agents.adapters.sandbox_adapter import SandboxTerminalAdapter, SandboxVerifyBackend
from app.modules.agents.adapters.sync_adapter import SyncHealthBackend
from app.modules.agents.adapters.terraform_plan_adapter import TerraformPlanAdapter
from app.modules.agents.adapters.warehouse_adapter import WarehouseGraphBackend
from app.modules.agents.application.budget import parse_prices
from app.modules.agents.application.knowledge import HybridKnowledge, KnowledgeIngestor
from app.modules.agents.application.launcher import InProcessLauncher, RunLauncher
from app.modules.agents.application.repo_agent import RepoAnalyst
from app.modules.agents.application.runner import AgentRunner, RunStores
from app.modules.agents.application.runs_port import AgentRunsFacade
from app.modules.agents.application.sessions import ERROR_NOT_FOUND as AGENT_NOT_FOUND
from app.modules.agents.application.sessions import AgentService
from app.modules.agents.application.tool_gateway import ToolGateway
from app.modules.agents.domain.entities import AgentRun, AgentSession
from app.modules.agents.domain.value_objects import AgentRunStatus, SessionStatus
from app.modules.agents.graph.runtime import LangGraphRuntime
from app.modules.agents.infrastructure.github_repository import GitHubRepositoryInspector
from app.modules.agents.infrastructure.knowledge import LangChainEmbedder, SqlKnowledgeStore
from app.modules.agents.infrastructure.knowledge_corpus import builtin_sources, catalog_sources
from app.modules.agents.infrastructure.llm import GatewayModelRouter, build_embeddings
from app.modules.agents.infrastructure.repositories import (
    SqlAgentMessageRepository,
    SqlAgentRunRepository,
    SqlAgentSessionRepository,
    SqlLlmCallRepository,
    SqlToolCallRepository,
)
from app.modules.agents.infrastructure.temporal_launcher import TemporalLauncher
from app.modules.agents.mock.knowledge import StaticKnowledge
from app.modules.agents.mock.runtime import MockRuntime
from app.modules.agents.ports.inbound import AgentToolsPort
from app.modules.agents.ports.outbound import AgentRuntime, ToolBackends
from app.modules.audit.application.services import AuditService
from app.modules.audit.infrastructure.recent import SqlRecentActivity
from app.modules.audit.infrastructure.repositories import SqlAuditRepository
from app.modules.catalog.application.queries import KindQueries
from app.modules.catalog.infrastructure.repositories import SqlKindRepository
from app.modules.catalog.ports.inbound import CatalogPort
from app.modules.cost.adapters.warehouse_adapter import WarehouseGraphAdapter, WarehouseScenarioProposer
from app.modules.cost.application.ingest.service import PricingIngestService
from app.modules.cost.application.services import CostService
from app.modules.cost.infrastructure.repositories import SqlSkuRepository, SqlUsageAssumptionRepository
from app.modules.cost.ports.outbound import PriceListSource
from app.modules.dsl.adapters.catalog_adapter import CatalogKindsAdapter
from app.modules.dsl.adapters.versions_adapter import DslGraphs, VersionsDslAdapter
from app.modules.dsl.adapters.warehouse_adapter import WarehouseDslAdapter
from app.modules.dsl.application.services import DslService
from app.modules.dsl.ports.inbound import DslPort
from app.modules.evidence.adapters.cost_adapter import CostPricer
from app.modules.evidence.adapters.projects_adapter import ProjectsArchitectureReader
from app.modules.evidence.adapters.terraform_adapter import TerraformRenderer
from app.modules.evidence.adapters.versions_adapter import (
    VersionsGraphAdapter,
    VersionsHeadAdapter,
    VersionsRefAdapter,
)
from app.modules.evidence.adapters.warehouse_adapter import WarehouseFixProposer
from app.modules.evidence.adapters.warehouse_graph_adapter import WarehouseProposalGraphSource
from app.modules.evidence.application.auto_scan import AutoScanSettings, AutoScanSweeper
from app.modules.evidence.application.auto_scan import run_loop as auto_scan_loop
from app.modules.evidence.application.findings import FindingService
from app.modules.evidence.application.impact import ProposalImpactService
from app.modules.evidence.application.policy import ERROR_NOT_FOUND as EVIDENCE_NOT_FOUND
from app.modules.evidence.application.quick_checks import QuickCheckService
from app.modules.evidence.application.runner import RunRunner
from app.modules.evidence.application.scan import ScanPipeline
from app.modules.evidence.application.scan_policy import ScanPolicyService
from app.modules.evidence.application.services import ReadService, RunService, enqueue_run
from app.modules.evidence.application.source_scan import SourceScanner
from app.modules.evidence.application.terminal import ScanTerminalTicketService
from app.modules.evidence.application.verify import DraftVerifier
from app.modules.evidence.domain.entities import Finding, FindingWaiver, Run
from app.modules.evidence.infrastructure.artifacts import EvidenceArtifactStore
from app.modules.evidence.infrastructure.repositories import (
    SqlCostEstimateRepository,
    SqlEvidenceRepository,
    SqlEvidenceTargetRepository,
    SqlFindingRepository,
    SqlFindingWaiverRepository,
    SqlRunRepository,
    SqlRunStepRepository,
    SqlScanPolicyRepository,
    SqlVersionWatchRepository,
)
from app.modules.evidence.infrastructure.sandbox.http import HttpSandbox
from app.modules.evidence.infrastructure.sandbox.local import LocalSandbox
from app.modules.evidence.infrastructure.sandbox.session import RepoSandbox
from app.modules.evidence.infrastructure.sandbox.temporal import TemporalSandbox
from app.modules.evidence.infrastructure.stats import SqlEvidenceStats
from app.modules.evidence.ports.inbound import EvidencePort, SourceScanPort
from app.modules.evidence.ports.outbound import SandboxRunner, VersionGraphSource
from app.modules.execution.adapters.terraform_adapter import TerraformSourceAdapter
from app.modules.execution.application.dto import StatusUpdate
from app.modules.execution.application.policy import ERROR_NOT_FOUND as EXECUTION_NOT_FOUND
from app.modules.execution.application.sandbox import ScanWorkspaceService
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
from app.modules.git_integration.adapters.agents_adapter import AgentsOnboardingRuns, AgentsRepoAnalyst
from app.modules.git_integration.adapters.evidence_adapter import (
    EvidenceCostReader,
    EvidenceEstimateReader,
    EvidenceFindingsDeltaReader,
    EvidenceRepoScanner,
)
from app.modules.git_integration.adapters.rate_limit import RedisWebhookLimiter
from app.modules.git_integration.adapters.terraform_adapter import (
    TerraformManagedExporter,
    TerraformPlanImporter,
    TerraformProposalRenderer,
)
from app.modules.git_integration.adapters.versions_adapter import VersionsCommitLinker, VersionsRangeReader
from app.modules.git_integration.adapters.warehouse_adapter import (
    WarehouseImportApplier,
    WarehouseOpenProposals,
    WarehouseRepoGraphReader,
)
from app.modules.git_integration.application.export import GitExportRunner, run_export_sweeper
from app.modules.git_integration.application.install_state import InstallStateSigner
from app.modules.git_integration.application.onboarding import (
    OnboardingRunner,
    start_onboarding_in_process,
)
from app.modules.git_integration.application.publisher import GitHubPrPublisher
from app.modules.git_integration.application.range_comment import RangeCommentService
from app.modules.git_integration.application.rate_limit import MemoryWebhookLimiter, RateLimiter
from app.modules.git_integration.application.runner import AutoApplyGuardrails, RepoSyncRunner
from app.modules.git_integration.application.services import GitService
from app.modules.git_integration.application.snapshots import BoundRepositorySnapshots
from app.modules.git_integration.application.webhooks import WebhookService
from app.modules.git_integration.infrastructure.github.client import GitHubClient
from app.modules.git_integration.infrastructure.github.source import GitHubRepoSource
from app.modules.git_integration.infrastructure.mock_source import MockRepoSource
from app.modules.git_integration.infrastructure.repositories import SqlGitStore
from app.modules.git_integration.ports.outbound import RepoAnalyst as RepoAnalystPort
from app.modules.git_integration.ports.outbound import RepoPublisher, RepoSource
from app.modules.identity.application import policy
from app.modules.identity.application.services import IdentityService
from app.modules.identity.infrastructure.repositories import (
    SqlMembershipRepository,
    SqlOrganizationRepository,
    SqlTokenRepository,
    SqlUserRepository,
)
from app.modules.insights.adapters.audit_adapter import RecentActivityAdapter
from app.modules.insights.adapters.cost_adapter import PricedRegionsAdapter
from app.modules.insights.adapters.evidence_adapter import EvidenceStatsAdapter
from app.modules.insights.adapters.projects_adapter import ProjectsDirectoryAdapter
from app.modules.insights.adapters.sync_adapter import SyncHealthAdapter
from app.modules.insights.adapters.versions_adapter import VersionStatsAdapter
from app.modules.insights.adapters.warehouse_adapter import ProposalStatsAdapter
from app.modules.insights.application.services import InsightsService
from app.modules.layout.application.services import LayoutService
from app.modules.layout.infrastructure.repositories import SqlLayoutRepository
from app.modules.layout.ports.inbound import LayoutPort
from app.modules.mcp.adapters.agents_adapter import AgentToolsProvider
from app.modules.mcp.adapters.rate_limit import RedisRateLimiter
from app.modules.mcp.application.rate_limit import MemoryRateLimiter
from app.modules.mcp.application.services import (
    PROPOSAL_SCOPE,
    RETRY_WINDOW_HOURS,
    McpService,
    McpSettings,
)
from app.modules.mcp.ports.outbound import (
    ArchitectureSummary as McpArchitectureSummary,
)
from app.modules.mcp.ports.outbound import ArchitectureTarget as McpArchitectureTarget
from app.modules.mcp.ports.outbound import (
    OrganizationArchitectures as McpOrganizationArchitectures,
)
from app.modules.projects.application.policy import (
    ERROR_ARCHITECTURE_NOT_FOUND,
    ERROR_PROJECT_NOT_FOUND,
)
from app.modules.projects.application.services import ProjectsService
from app.modules.projects.domain.entities import Architecture, Project
from app.modules.projects.infrastructure.directory import SqlProjectsDirectory
from app.modules.projects.infrastructure.repositories import (
    SqlArchitectureRepository,
    SqlProjectRepository,
)
from app.modules.projects.ports.inbound import ProjectsFacade
from app.modules.sync.application.services import SyncService
from app.modules.sync.infrastructure.repositories import SqlSyncRepository
from app.modules.sync.ports.inbound import SyncPort
from app.modules.terraform.adapters.catalog_adapter import CatalogKindAdapter
from app.modules.terraform.adapters.versions_adapter import VersionsSnapshotAdapter
from app.modules.terraform.adapters.warehouse_adapter import WarehouseAdapter, WarehouseDraftGraphs
from app.modules.terraform.application.ci_import import CiPlanImporter
from app.modules.terraform.application.export_runner import ExportRunner
from app.modules.terraform.application.exporter import TerraformExporter
from app.modules.terraform.application.git_export import GitExportService
from app.modules.terraform.application.plans import TerraformPlanService
from app.modules.terraform.application.policy import ERROR_NOT_FOUND as TERRAFORM_NOT_FOUND
from app.modules.terraform.application.runner import ImportRunner
from app.modules.terraform.application.services import ExportService, ImportService
from app.modules.terraform.domain.entities import ExportJob, ImportJob
from app.modules.terraform.infrastructure.artifacts import ArtifactStoreAdapter
from app.modules.terraform.infrastructure.repositories import (
    SqlExportJobRepository,
    SqlImportJobRepository,
    SqlTerraformPlanRepository,
)
from app.modules.terraform.ports.inbound import DraftRenderPort, PlanImportPort, TerraformPort
from app.modules.terraform.ports.outbound import VersionSnapshots
from app.modules.ui_schema.adapters.catalog_adapter import CatalogKindReader
from app.modules.ui_schema.adapters.changeset_adapter import WarehouseChangeSubmitter
from app.modules.ui_schema.adapters.evidence_adapter import EvidenceBadgeReader
from app.modules.ui_schema.adapters.layout_adapter import LayoutReaderAdapter, LayoutWriterAdapter
from app.modules.ui_schema.adapters.warehouse_adapter import WarehouseGraphReader
from app.modules.ui_schema.application.actions import ActionService
from app.modules.ui_schema.application.services import ViewService
from app.modules.versions.adapters.warehouse_adapter import WarehouseReaderAdapter
from app.modules.versions.application.services import VersionRecorder, VersionsService
from app.modules.versions.infrastructure.repositories import SqlVersionRepository
from app.modules.versions.infrastructure.stats import SqlVersionStats
from app.modules.versions.ports.inbound import (
    VersionSnapshots as VersionsSnapshotPort,
)
from app.modules.versions.ports.inbound import (
    VersionsPort as VersionsInbound,
)
from app.modules.warehouse.adapters.catalog_adapter import CatalogKindLookupAdapter
from app.modules.warehouse.adapters.projects_adapter import ProjectsScopeAdapter
from app.modules.warehouse.adapters.versions_adapter import VersionsRecorder
from app.modules.warehouse.application.change_set_facade import ChangeSetFacade
from app.modules.warehouse.application.queries import WarehouseQueries
from app.modules.warehouse.application.services import ChangeSetService
from app.modules.warehouse.application.validation import ChangeSetValidator
from app.modules.warehouse.domain.change_set.codes import ERROR_NOT_FOUND as WAREHOUSE_NOT_FOUND
from app.modules.warehouse.domain.entities import ChangeSet, Proposal
from app.modules.warehouse.infrastructure.proposal_stats import SqlProposalStats
from app.modules.warehouse.infrastructure.repositories import (
    SqlChangeSetRepository,
    SqlConflictRepository,
    SqlGraphRepository,
    SqlProposalRepository,
    SqlProvenanceRepository,
)
from app.modules.warehouse.ports.inbound import ImportAcceptPort, WarehousePort
from app.shared.audit import AuditTrail
from app.shared.authz import ActorContext, Principal, Role
from app.shared.clock import utcnow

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


# --- audit + sync (cross-cutting sinks) --------------------------------------------------------


def build_audit_service(session: AsyncSession) -> AuditService:
    """Appends share the caller's session: an audit failure fails the action (fail closed)."""
    return AuditService(SqlAuditRepository(session))


def get_audit_service(session: WriteSession) -> AuditService:
    return build_audit_service(session)


AuditServiceDep = Annotated[AuditService, Depends(get_audit_service)]


def get_audit_port(service: AuditServiceDep) -> AuditTrail:
    """``AuditPort`` for agents/mcp (``app.modules.audit.ports.inbound``)."""
    return service


AuditPortDep = Annotated[AuditTrail, Depends(get_audit_port)]


def build_audit_port(session: AsyncSession) -> AuditTrail:
    return build_audit_service(session)


def build_sync_service(session: AsyncSession) -> SyncService:
    return SyncService(SqlSyncRepository(session))


def get_sync_service(session: WriteSession) -> SyncService:
    return build_sync_service(session)


SyncServiceDep = Annotated[SyncService, Depends(get_sync_service)]


def get_sync_port(service: SyncServiceDep) -> SyncPort:
    """``SyncPort`` for agents/mcp: report attempts, read project Sync Health."""
    return service


SyncPortDep = Annotated[SyncPort, Depends(get_sync_port)]


def build_sync_port(session: AsyncSession) -> SyncPort:
    return build_sync_service(session)


# --- identity --------------------------------------------------------------------------------


def get_identity_service(session: WriteSession, settings: AppSettings) -> IdentityService:
    """Identity opens a transactional session: authentication itself writes ``last_used_at``."""
    return IdentityService(
        session,
        settings,
        orgs=SqlOrganizationRepository(session),
        users=SqlUserRepository(session),
        memberships=SqlMembershipRepository(session),
        tokens=SqlTokenRepository(session),
        audit=build_audit_service(session),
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
    session: WriteSession,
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
    session: WriteSession,
    catalog: Annotated[CatalogPort, Depends(get_catalog_port)],
) -> ChangeSetValidator:
    """One validator per request: it caches the catalog and reads the live graph."""
    return ChangeSetValidator(SqlGraphRepository(session), CatalogKindLookupAdapter(catalog))


WarehouseValidatorDep = Annotated[ChangeSetValidator, Depends(get_warehouse_validator)]


def get_versions_port(
    session: WriteSession,
) -> VersionsInbound:
    """Versions' inbound port: the warehouse freezes a version inside its apply transaction."""
    return VersionRecorder(SqlVersionRepository(session))


VersionsInboundDep = Annotated[VersionsInbound, Depends(get_versions_port)]


def get_warehouse_service(
    session: WriteSession,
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
        audit=build_audit_service(session),
        sync=build_sync_service(session),
    )


WarehouseServiceDep = Annotated[ChangeSetService, Depends(get_warehouse_service)]


def get_warehouse_port(
    session: WriteSession,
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
        SqlChangeSetRepository(session),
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
    """Estimates over a stored architecture: prices + the warehouse graph + saved assumptions."""
    return CostService(
        SqlSkuRepository(session),
        WarehouseGraphAdapter(warehouse),
        assumptions=SqlUsageAssumptionRepository(session),
    )


ArchitectureCostServiceDep = Annotated[CostService, Depends(get_architecture_cost_service)]


def get_scenario_cost_service(session: WriteSession, warehouse: WarehousePortDep) -> CostService:
    """Applying a scenario writes assumptions and a proposal in one transaction."""
    return CostService(
        SqlSkuRepository(session),
        WarehouseGraphAdapter(warehouse),
        assumptions=SqlUsageAssumptionRepository(session),
        proposer=WarehouseScenarioProposer(warehouse),
    )


ScenarioCostServiceDep = Annotated[CostService, Depends(get_scenario_cost_service)]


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
        SqlSkuRepository(session),
        WarehouseGraphAdapter(build_warehouse_port(session, settings)),
        assumptions=SqlUsageAssumptionRepository(session),
    )


def get_versions_service(
    session: WriteSession,
    warehouse: WarehousePortDep,
) -> VersionsService:
    """Versions reads the graph and proposes a restore through the warehouse port."""
    return VersionsService(SqlVersionRepository(session), WarehouseReaderAdapter(warehouse))


VersionsServiceDep = Annotated[VersionsService, Depends(get_versions_service)]


# --- layout ------------------------------------------------------------------------------------


def get_layout_service(
    session: WriteSession,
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
    settings: AppSettings,
) -> ViewService:
    return ViewService(
        WarehouseGraphReader(warehouse),
        CatalogKindReader(catalog),
        LayoutReaderAdapter(layouts),
        auto_layout=settings.ui_auto_layout_enabled,
        max_nodes=settings.ui_layout_max_nodes,
        max_depth=settings.ui_layout_max_depth,
    )


ViewServiceDep = Annotated[ViewService, Depends(get_view_service)]


# --- dsl ---------------------------------------------------------------------------------------


def _dsl_service(catalog: CatalogPort, warehouse: WarehousePort, versions: VersionsService) -> DslService:
    head = WarehouseDslAdapter(warehouse)
    return DslService(
        CatalogKindsAdapter(catalog),
        DslGraphs(head, VersionsDslAdapter(versions)),
        head,
    )


def get_dsl_service(
    catalog: Annotated[CatalogPort, Depends(get_catalog_port)],
    warehouse: WarehousePortDep,
    versions: VersionsServiceDep,
) -> DslService:
    """Stateless ``.octo`` parse/compile/print over catalog, warehouse and versions ports."""
    return _dsl_service(catalog, warehouse, versions)


DslServiceDep = Annotated[DslService, Depends(get_dsl_service)]


def get_dsl_port(service: DslServiceDep) -> DslPort:
    """The DSL's inbound port for agents/mcp (the service implements it structurally)."""
    return service


DslPortDep = Annotated[DslPort, Depends(get_dsl_port)]


def build_dsl_port(session: AsyncSession, settings: Settings) -> DslPort:
    """The DSL port wired without FastAPI, for callers that own a session (agent workers)."""
    warehouse = build_warehouse_port(session, settings)
    versions = VersionsService(SqlVersionRepository(session), WarehouseReaderAdapter(warehouse))
    return _dsl_service(build_catalog_port(session, settings), warehouse, versions)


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
    session: WriteSession,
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
    session: WriteSession,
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
    return build_warehouse_queries(session, settings)


def build_import_accept_port(session: AsyncSession, settings: Settings) -> ImportAcceptPort:
    """The system accept of repository imports (git auto-apply), in the caller's session."""
    return build_warehouse_queries(session, settings)


def build_warehouse_queries(session: AsyncSession, settings: Settings) -> WarehouseQueries:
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
        audit=build_audit_service(session),
        sync=build_sync_service(session),
    )
    return WarehouseQueries(
        SqlGraphRepository(session),
        validator,
        service,
        ProjectsScopeAdapter(projects),
        SqlProposalRepository(session),
        SqlChangeSetRepository(session),
    )


def build_warehouse_adapter(session: AsyncSession, settings: Settings) -> WarehouseAdapter:
    return WarehouseAdapter(build_warehouse_port(session, settings))


def get_warehouse_adapter(
    session: WriteSession,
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
        sync=build_sync_port,
        audit=build_audit_port,
    )


def build_plan_importer(settings: Settings) -> PlanImportPort:
    """Synchronous CI/repository plan import (the git sync job is already in the background)."""
    return CiPlanImporter(
        runner=build_import_runner(settings),
        jobs=SqlImportJobRepository,
        warehouse=lambda session: build_warehouse_adapter(session, settings),
    )


def get_import_runner(settings: AppSettings) -> ImportRunner:
    return build_import_runner(settings)


def get_import_service(
    session: WriteSession,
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
        audit=build_audit_service(session),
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
    session: WriteSession,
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
    session: WriteSession,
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


def get_terraform_draft_port(
    snapshots: VersionSnapshotsDep,
    catalog: Annotated[CatalogPort, Depends(get_catalog_port)],
    warehouse: WarehousePortDep,
) -> DraftRenderPort:
    """Render the live head or a proposal's resulting graph (the Terraform page's Live view)."""
    return TerraformExporter(snapshots, CatalogKindAdapter(catalog), drafts=WarehouseDraftGraphs(warehouse))


TerraformDraftPortDep = Annotated[DraftRenderPort, Depends(get_terraform_draft_port)]


def build_terraform_plan_service(
    session: AsyncSession, snapshots: VersionSnapshots, catalog: CatalogPort, warehouse: WarehousePort
) -> TerraformPlanService:
    kinds = CatalogKindAdapter(catalog)
    drafts = WarehouseDraftGraphs(warehouse)
    return TerraformPlanService(
        SqlTerraformPlanRepository(session),
        drafts=drafts,
        kinds=kinds,
        exporter=TerraformExporter(snapshots, kinds, drafts=drafts),
        audit=build_audit_service(session),
    )


def get_terraform_plan_service(
    session: WriteSession,
    snapshots: VersionSnapshotsDep,
    catalog: Annotated[CatalogPort, Depends(get_catalog_port)],
    warehouse: WarehousePortDep,
) -> TerraformPlanService:
    """Generation plans: drafts written by the IaC agent, approved by people."""
    return build_terraform_plan_service(session, snapshots, catalog, warehouse)


TerraformPlanServiceDep = Annotated[TerraformPlanService, Depends(get_terraform_plan_service)]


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
        sync=build_sync_port,
        plans=SqlTerraformPlanRepository,
    )


def get_export_runner(settings: AppSettings) -> ExportRunner:
    return build_export_runner(settings)


def get_export_service(
    session: WriteSession,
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
        audit=build_audit_service(session),
        sync=build_sync_service(session),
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
    session: WriteSession,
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


def get_scan_terminal_ticket_service(settings: AppSettings) -> ScanTerminalTicketService:
    return ScanTerminalTicketService(signer=_get_ticket_signer(settings), settings=settings)


ScanTerminalTicketServiceDep = Annotated[ScanTerminalTicketService, Depends(get_scan_terminal_ticket_service)]


def get_agent_sandbox_terminal(settings: AppSettings) -> SandboxTerminalAdapter:
    """Read-only tickets for the sandbox of an agent's check (same signer as scan terminals)."""
    return SandboxTerminalAdapter(get_scan_terminal_ticket_service(settings))


AgentSandboxTerminalDep = Annotated[SandboxTerminalAdapter, Depends(get_agent_sandbox_terminal)]


def get_workspace_service(
    session: WriteSession,
    settings: AppSettings,
    audit: AuditServiceDep,
) -> WorkspaceService:
    client = get_temporal_client()
    return WorkspaceService(
        SqlWorkspaceRepository(session),
        SqlTerminalTicketRepository(session),
        orchestrator=TemporalWorkspaceOrchestrator(client, settings) if client is not None else None,
        signer=_get_ticket_signer(settings),
        settings=settings,
        terraform=build_workspace_terraform_source(session, settings),
        audit=audit,
    )


def build_workspace_terraform_source(session: AsyncSession, settings: Settings) -> TerraformSourceAdapter:
    """Load Terraform into a sandbox: versions and drafts (head or proposal) through one exporter."""
    exporter = TerraformExporter(
        VersionsSnapshotAdapter(build_version_snapshots(session, settings)),
        CatalogKindAdapter(build_catalog_port(session, settings)),
        drafts=WarehouseDraftGraphs(build_warehouse_port(session, settings)),
    )
    return TerraformSourceAdapter(exporter, exporter)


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
    session: WriteSession,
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


def build_scan_workspace_service(session: AsyncSession, settings: Settings) -> ScanWorkspaceService:
    """The workflow activity that creates an ephemeral scan workspace (own session/commit)."""
    return ScanWorkspaceService(SqlWorkspaceRepository(session), settings=settings)


async def record_workspace_status(update: StatusUpdate) -> bool:
    """Lifecycle workflow status write, in its own short transaction (worker activity)."""
    async with session_scope() as session:
        changed = await StatusRecorder(SqlWorkspaceRepository(session)).apply(update)
        await session.commit()
        return changed


# --- evidence ----------------------------------------------------------------------------------


def build_version_snapshots(session: AsyncSession, settings: Settings) -> VersionsSnapshotPort:
    """A version snapshot wired without FastAPI, for the scan runner and worker activities."""
    warehouse = build_warehouse_port(session, settings)
    return VersionsService(SqlVersionRepository(session), WarehouseReaderAdapter(warehouse))


def build_terraform_port(session: AsyncSession, settings: Settings) -> TerraformPort:
    """The render facade over a caller-owned session (evidence's scan pipeline)."""
    return TerraformExporter(
        VersionsSnapshotAdapter(build_version_snapshots(session, settings)),
        CatalogKindAdapter(build_catalog_port(session, settings)),
    )


def build_projects_facade(session: AsyncSession) -> ProjectsFacade:
    return ProjectsService(
        session,
        projects=SqlProjectRepository(session),
        architectures=SqlArchitectureRepository(session),
    )


def build_scan_pipeline(session: AsyncSession, settings: Settings) -> ScanPipeline:
    """One pipeline over a caller-owned session (the in-process runner and Temporal activities)."""
    return ScanPipeline(
        session,
        runs=SqlRunRepository(session),
        steps=SqlRunStepRepository(session),
        evidence=SqlEvidenceRepository(session),
        targets=SqlEvidenceTargetRepository(session),
        findings=SqlFindingRepository(session),
        costs=SqlCostEstimateRepository(session),
        renderer=TerraformRenderer(build_terraform_port(session, settings)),
        versions=VersionsGraphAdapter(build_version_snapshots(session, settings)),
        pricer=CostPricer(build_cost_service(session, settings)),
        architectures=ProjectsArchitectureReader(build_projects_facade(session)),
        sandbox_backend=settings.evidence_sandbox_backend,
        sync=build_sync_service(session),
        checkov_timeout=settings.evidence_scan_timeout_seconds,
        opa_policy_dir=settings.evidence_opa_policy_dir,
        artifacts=EvidenceArtifactStore(settings),
    )


def build_run_runner(settings: Settings) -> RunRunner:
    if settings.evidence_sandbox_backend == "http":
        token = settings.execution_scan_token
        sandbox: SandboxRunner = HttpSandbox(
            url=settings.execution_scan_url or "",
            token=token.get_secret_value() if token is not None else "",
            timeout_seconds=settings.execution_scan_timeout_seconds,
        )
    else:
        sandbox = LocalSandbox(max_output_bytes=settings.evidence_max_tool_output_bytes)
    return RunRunner(
        pipeline=lambda session: build_scan_pipeline(session, settings),
        sandbox=sandbox,
    )


def build_source_scanner(settings: Settings) -> SourceScanPort:
    """Repository scans (Git sync): scanners + credential-free plan in one sandbox pass.

    Uses the same backend as version scans: the node in hosted deployments, this host locally.
    """
    return SourceScanner(
        pipeline=lambda session: build_scan_pipeline(session, settings),
        sandbox=build_sandbox_runner(settings),
        backend=settings.evidence_sandbox_backend,
        # A plugin directory is a path on *this* host; a remote sandbox brings its own mirror.
        plugin_dir=settings.terraform_plugin_dir if settings.evidence_sandbox_backend == "local" else None,
        checkov_timeout=settings.evidence_scan_timeout_seconds,
        opa_policy_dir=settings.evidence_opa_policy_dir,
    )


def build_run_service(session: AsyncSession, settings: Settings) -> RunService:
    """The run service over a caller-owned session (the auto-scan sweeper)."""
    return RunService(
        session,
        runs=SqlRunRepository(session),
        versions=VersionsGraphAdapter(build_version_snapshots(session, settings)),
        runner=build_run_runner(settings),
        settings=settings,
        audit=build_audit_service(session),
        sync=build_sync_service(session),
    )


def build_auto_scan_sweeper(session: AsyncSession, settings: Settings) -> AutoScanSweeper:
    return AutoScanSweeper(
        heads=VersionsHeadAdapter(
            VersionsService(
                SqlVersionRepository(session), WarehouseReaderAdapter(build_warehouse_port(session, settings))
            )
        ),
        policies=SqlScanPolicyRepository(session),
        watches=SqlVersionWatchRepository(session),
        runs=SqlRunRepository(session),
        findings=SqlFindingRepository(session),
        starter=build_run_service(session, settings),
        settings=AutoScanSettings(
            quiet_seconds=settings.evidence_auto_scan_quiet_seconds,
            lookback_hours=settings.evidence_auto_scan_lookback_hours,
            max_starts=settings.evidence_auto_scan_max_starts,
        ),
    )


async def run_auto_scan(settings: Settings) -> None:
    """Lifespan task: sweep quiet version heads, mark orphans, start opted-in scans."""
    runner = build_run_runner(settings)

    async def enqueue(run: Run) -> None:
        await enqueue_run(run, settings=settings, runner=runner)

    await auto_scan_loop(
        session_scope,
        lambda session: build_auto_scan_sweeper(session, settings),
        enqueue,
        interval=settings.evidence_auto_scan_interval_seconds,
    )


def get_scan_policy_service(
    session: WriteSession,
) -> ScanPolicyService:
    return ScanPolicyService(SqlScanPolicyRepository(session), audit=build_audit_service(session))


ScanPolicyServiceDep = Annotated[ScanPolicyService, Depends(get_scan_policy_service)]


def get_run_runner(settings: AppSettings) -> RunRunner:
    return build_run_runner(settings)


RunRunnerDep = Annotated[RunRunner, Depends(get_run_runner)]


def get_evidence_versions(session: WriteSession, settings: AppSettings) -> VersionGraphSource:
    """The version graph evidence prices and maps, over the request's session."""
    return VersionsGraphAdapter(build_version_snapshots(session, settings))


EvidenceVersionsDep = Annotated[VersionGraphSource, Depends(get_evidence_versions)]


def get_run_service(
    session: WriteSession,
    versions: EvidenceVersionsDep,
    runner: RunRunnerDep,
    settings: AppSettings,
) -> RunService:
    return RunService(
        session,
        runs=SqlRunRepository(session),
        versions=versions,
        runner=runner,
        settings=settings,
        audit=build_audit_service(session),
        sync=build_sync_service(session),
    )


RunServiceDep = Annotated[RunService, Depends(get_run_service)]


def get_read_service(
    session: WriteSession,
    projects: Annotated[ProjectsFacade, Depends(get_projects_facade)],
    settings: AppSettings,
    warehouse: WarehousePortDep,
) -> ReadService:
    return ReadService(
        runs=SqlRunRepository(session),
        steps=SqlRunStepRepository(session),
        findings=SqlFindingRepository(session),
        waivers=SqlFindingWaiverRepository(session),
        costs=SqlCostEstimateRepository(session),
        architectures=ProjectsArchitectureReader(projects),
        artifacts=EvidenceArtifactStore(settings),
        versions=VersionsRefAdapter(
            VersionsService(SqlVersionRepository(session), WarehouseReaderAdapter(warehouse))
        ),
    )


ReadServiceDep = Annotated[ReadService, Depends(get_read_service)]


def get_evidence_port(read: ReadServiceDep) -> EvidencePort:
    """The facade agents/MCP will import; the read service already implements it."""
    return read


EvidencePortDep = Annotated[EvidencePort, Depends(get_evidence_port)]


@dataclass(frozen=True, slots=True)
class ResolvedRun:
    """``{run}`` plus the caller, resolved against that run's organization."""

    actor: ActorContext
    run: Run


async def get_run_context(
    run: Annotated[str, Path(min_length=1, max_length=64, description="Run public id (run_…)")],
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    session: WriteSession,
) -> ResolvedRun:
    """Load the run unscoped, then prove the caller may see its org (404 either way)."""
    run_id = _decode_or_404(run, IdPrefix.RUN, EVIDENCE_NOT_FOUND, "Run")
    found = await SqlRunRepository(session).get(run_id)
    if found is None:
        raise NotFoundError("Run not found", code=EVIDENCE_NOT_FOUND)
    actor = await _resolve_org_actor(
        identity, principal, found.org_id, error_code=EVIDENCE_NOT_FOUND, what="Run"
    )
    return ResolvedRun(actor=actor, run=found)


RunContext = Annotated[ResolvedRun, Depends(get_run_context)]


@dataclass(frozen=True, slots=True)
class ResolvedFinding:
    """``{finding}`` plus its active waiver, resolved against the finding's organization."""

    actor: ActorContext
    finding: Finding
    waiver: FindingWaiver | None


async def get_finding_context(
    finding: Annotated[str, Path(min_length=1, max_length=64, description="Finding public id (fnd_…)")],
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    session: WriteSession,
) -> ResolvedFinding:
    finding_uuid = _decode_or_404(finding, IdPrefix.FINDING, EVIDENCE_NOT_FOUND, "Finding")
    found = await SqlFindingRepository(session).get(finding_uuid)
    if found is None:
        raise NotFoundError("Finding not found", code=EVIDENCE_NOT_FOUND)
    actor = await _resolve_org_actor(
        identity, principal, found.org_id, error_code=EVIDENCE_NOT_FOUND, what="Finding"
    )
    waiver = await SqlFindingWaiverRepository(session).active(found.org_id, found.fingerprint, at=utcnow())
    return ResolvedFinding(actor=actor, finding=found, waiver=waiver)


FindingContext = Annotated[ResolvedFinding, Depends(get_finding_context)]


def get_finding_service(
    session: WriteSession,
    settings: AppSettings,
) -> FindingService:
    return FindingService(
        session,
        findings=SqlFindingRepository(session),
        waivers=SqlFindingWaiverRepository(session),
        proposer=WarehouseFixProposer(build_warehouse_port(session, settings)),
        audit=build_audit_service(session),
    )


FindingServiceDep = Annotated[FindingService, Depends(get_finding_service)]


def get_proposal_impact_service(
    session: WriteSession,
    settings: AppSettings,
) -> ProposalImpactService:
    return ProposalImpactService(
        graphs=WarehouseProposalGraphSource(build_warehouse_port(session, settings)),
        pricer=CostPricer(build_cost_service(session, settings)),
        architectures=ProjectsArchitectureReader(build_projects_facade(session)),
    )


ProposalImpactServiceDep = Annotated[ProposalImpactService, Depends(get_proposal_impact_service)]


def get_quick_check_service(warehouse: WarehousePortDep) -> QuickCheckService:
    return QuickCheckService(WarehouseProposalGraphSource(warehouse))


QuickCheckServiceDep = Annotated[QuickCheckService, Depends(get_quick_check_service)]


# --- git integration (phase 1: mocked repository sources) --------------------------------------


def build_proposal_impact_service(session: AsyncSession, settings: Settings) -> ProposalImpactService:
    return ProposalImpactService(
        graphs=WarehouseProposalGraphSource(build_warehouse_port(session, settings)),
        pricer=CostPricer(build_cost_service(session, settings)),
        architectures=ProjectsArchitectureReader(build_projects_facade(session)),
    )


def build_github_client(settings: Settings) -> GitHubClient | None:
    """The App client, or ``None`` when the deployment has no GitHub App configured."""
    if not settings.github_enabled or settings.github_app_id is None:
        return None
    key = settings.github_private_key()
    if not key:
        return None
    return GitHubClient(
        app_id=settings.github_app_id,
        private_key=key,
        api_url=settings.github_api_url,
    )


def build_repo_sources(settings: Settings) -> dict[str, RepoSource]:
    """Providers a repository can be bound to: the App when configured, plus fixtures."""
    sources: dict[str, RepoSource] = {"mock": MockRepoSource()}
    client = build_github_client(settings)
    if client is not None:
        sources["github"] = GitHubRepoSource(client, max_archive_bytes=settings.github_archive_max_bytes)
    return sources


def build_repo_analyst(settings: Settings) -> RepoAnalystPort | None:
    """A9 over the evidence sandbox; ``None`` without a model or when switched off."""
    if not settings.agents_repo_analyst:
        return None
    router = GatewayModelRouter(settings)
    if not router.configured:
        return None
    sandbox = RepoSandbox(
        backend=settings.evidence_sandbox_backend,
        remote=None if settings.evidence_sandbox_backend == "local" else build_sandbox_runner(settings),
    )
    agent = RepoAnalyst(
        thinkers=ModelRepoThinkers(router, prices=parse_prices(settings.agents_model_prices)),
        workspaces=EvidenceRepoWorkspaces(sandbox),
    )
    return AgentsRepoAnalyst(
        agent,
        max_steps=settings.agents_repo_max_steps,
        max_fixes=settings.agents_repo_max_fixes,
    )


def build_repo_sync_runner(settings: Settings) -> RepoSyncRunner:
    """The sync job: repository source → evidence source scan (+plan) → terraform import → impact."""
    return RepoSyncRunner(
        sources=build_repo_sources(settings),
        scanner=EvidenceRepoScanner(build_source_scanner(settings)),
        importer=TerraformPlanImporter(build_plan_importer(settings)),
        store=SqlGitStore,
        graphs=lambda session: WarehouseRepoGraphReader(build_warehouse_port(session, settings)),
        costs=lambda session: EvidenceCostReader(build_proposal_impact_service(session, settings)),
        sync=build_sync_port,
        audit=build_audit_port,
        publisher=build_repo_publisher(settings),
        analyst=build_repo_analyst(settings),
        applier=lambda session: WarehouseImportApplier(build_import_accept_port(session, settings)),
        versions=lambda session: build_version_linker(session, settings),
        guardrails=AutoApplyGuardrails(
            max_removals=settings.git_auto_apply_max_removals,
            max_ops=settings.git_auto_apply_max_ops,
        ),
    )


def build_repo_publisher(
    settings: Settings,
) -> Callable[[AsyncSession], RepoPublisher | None] | None:
    """Per-session publisher: the comment row is written in the sync's own transaction."""
    if not settings.github_enabled:
        return None
    client = build_github_client(settings)
    if client is None:
        return None
    return lambda session: GitHubPrPublisher(SqlGitStore(session), client)


def build_managed_exporter(session: AsyncSession, settings: Settings) -> TerraformManagedExporter:
    """A version rendered for a binding's managed folder (module layout, the approved spec)."""
    snapshots = VersionsSnapshotAdapter(build_version_snapshots(session, settings))
    catalog = build_catalog_port(session, settings)
    warehouse = build_warehouse_port(session, settings)
    kinds = CatalogKindAdapter(catalog)
    exporter = TerraformExporter(snapshots, kinds, drafts=WarehouseDraftGraphs(warehouse))
    plans = build_terraform_plan_service(session, snapshots, catalog, warehouse)
    return TerraformManagedExporter(GitExportService(exporter, kinds, plans))


def build_version_linker(session: AsyncSession, settings: Settings) -> VersionsCommitLinker:
    warehouse = build_warehouse_port(session, settings)
    return VersionsCommitLinker(
        VersionsService(SqlVersionRepository(session), WarehouseReaderAdapter(warehouse))
    )


def build_git_export_runner(settings: Settings) -> GitExportRunner:
    """Platform → git: the applied head version into the managed folder (one rolling PR)."""
    return GitExportRunner(
        exporter=lambda session: build_managed_exporter(session, settings),
        versions=lambda session: build_version_linker(session, settings),
        scanner=EvidenceRepoScanner(build_source_scanner(settings)),
        store=SqlGitStore,
        audit=build_audit_port,
        github=build_github_client(settings) if settings.github_enabled else None,
        quiet_seconds=settings.git_export_quiet_seconds,
    )


def get_git_export_runner(settings: AppSettings) -> GitExportRunner:
    return build_git_export_runner(settings)


GitExportRunnerDep = Annotated[GitExportRunner, Depends(get_git_export_runner)]


async def run_git_export(settings: Settings) -> None:
    """Lifespan task: push applied versions of every auto-push binding (see ``GitExportRunner``)."""
    await run_export_sweeper(
        build_git_export_runner(settings),
        interval_seconds=settings.git_export_interval_seconds,
        max_per_sweep=settings.git_export_max_per_sweep,
    )


def get_repo_sync_runner(settings: AppSettings) -> RepoSyncRunner:
    return build_repo_sync_runner(settings)


def build_onboarding_runner(
    settings: Settings, *, sync_runner: RepoSyncRunner | None = None
) -> OnboardingRunner:
    """Repository onboarding (G2): import or design (agents, as the person), then assess."""
    agents = AgentsOnboardingRuns(
        AgentRunsFacade(lambda session: build_agent_service(session, settings), build_run_launcher(settings))
    )
    return OnboardingRunner(
        snapshots=BoundRepositorySnapshots(sources=build_repo_sources(settings), store=SqlGitStore),
        sync_runner=sync_runner or build_repo_sync_runner(settings),
        store=SqlGitStore,
        sync=build_sync_port,
        audit=build_audit_port,
        agents=agents,
    )


def get_github_client(settings: AppSettings) -> GitHubClient | None:
    """The App client the routes and the service share (``None`` without an App)."""
    return build_github_client(settings)


def get_repo_sources(settings: AppSettings) -> dict[str, RepoSource]:
    return build_repo_sources(settings)


def get_git_service(
    session: WriteSession,
    runner: Annotated[RepoSyncRunner, Depends(get_repo_sync_runner)],
    settings: AppSettings,
    client: Annotated[GitHubClient | None, Depends(get_github_client)],
    sources: Annotated[dict[str, RepoSource], Depends(get_repo_sources)],
    *,
    drafts: TerraformDraftPortDep,
) -> GitService:
    return GitService(
        session,
        SqlGitStore(session),
        sources=sources,
        runner=runner,
        audit=build_audit_service(session),
        sync=build_sync_service(session),
        github=client,
        install_state=InstallStateSigner(settings.jwt_secret(), issuer=settings.auth_jwt_issuer),
        app_slug=settings.github_app_slug,
        setup_redirect_url=settings.github_setup_redirect_url,
        renderer=TerraformProposalRenderer(drafts),
        publisher=GitHubPrPublisher(SqlGitStore(session), client) if client is not None else None,
        writer=client,
        versions=build_version_linker(session, settings),
        proposals=WarehouseOpenProposals(build_warehouse_port(session, settings)),
        onboard=lambda onboarding_id: start_onboarding_in_process(
            build_onboarding_runner(settings, sync_runner=runner), onboarding_id
        ),
    )


GitServiceDep = Annotated[GitService, Depends(get_git_service)]


def get_webhook_limiter() -> RateLimiter:
    return RedisWebhookLimiter(get_redis(), MemoryWebhookLimiter())


WebhookLimiterDep = Annotated[RateLimiter, Depends(get_webhook_limiter)]


def get_webhook_service(
    session: WriteSession,
    settings: AppSettings,
    git: GitServiceDep,
    limiter: WebhookLimiterDep,
) -> WebhookService:
    secret = (
        settings.github_webhook_secret.get_secret_value()
        if settings.github_enabled and settings.github_webhook_secret is not None
        else None
    )
    return WebhookService(
        session,
        SqlGitStore(session),
        git,
        build_audit_service(session),
        limiter,
        secret=secret,
        per_minute=settings.github_webhooks_per_minute,
        max_bytes=settings.github_webhook_max_bytes,
    )


WebhookServiceDep = Annotated[WebhookService, Depends(get_webhook_service)]


def get_range_comment_service(
    versions: VersionsServiceDep,
    read: ReadServiceDep,
) -> RangeCommentService:
    """PR comment for a version range: versions (lookup + snapshots) and evidence (delta + cost)."""
    return RangeCommentService(
        VersionsRangeReader(versions, versions),
        EvidenceFindingsDeltaReader(read),
        EvidenceEstimateReader(read),
    )


RangeCommentServiceDep = Annotated[RangeCommentService, Depends(get_range_comment_service)]


# --- ui_schema actions + component record ------------------------------------------------------


def get_action_service(
    warehouse: WarehousePortDep,
    service: WarehouseServiceDep,
    catalog: Annotated[CatalogPort, Depends(get_catalog_port)],
    layouts: LayoutPortDep,
    evidence: EvidencePortDep,
) -> ActionService:
    """Canvas writes go through the warehouse change-set pipeline (``ChangeSetFacade``), never
    around it; positions go to the layout module."""
    return ActionService(
        WarehouseGraphReader(warehouse),
        CatalogKindReader(catalog),
        WarehouseChangeSubmitter(ChangeSetFacade(service)),
        LayoutWriterAdapter(layouts),
        EvidenceBadgeReader(evidence),
    )


ActionServiceDep = Annotated[ActionService, Depends(get_action_service)]


# --- agents ----------------------------------------------------------------------------------------


def build_agent_runtime(settings: Settings, *, checkpointer: Any | None = None) -> AgentRuntime:
    """The one place a runtime is chosen. ``langgraph`` without a provider falls back to the mock
    locally; staging/production refuse to start that way (``Settings`` validation)."""
    if settings.agents_runtime == "mock":
        return MockRuntime()
    if settings.agents_runtime == "langgraph":
        runtime = LangGraphRuntime(
            GatewayModelRouter(settings),
            token_budget=settings.agents_run_token_budget,
            prices=parse_prices(settings.agents_model_prices),
            max_tool_steps=settings.agents_max_tool_steps,
            checkpointer=checkpointer,
            sandbox_verify=settings.agents_sandbox_verify,
        )
        return runtime if runtime.configured else MockRuntime()
    raise ValueError(f"Unknown agents runtime {settings.agents_runtime!r}")  # pragma: no cover


def build_evidence_port(session: AsyncSession, settings: Settings) -> ReadService:
    """Evidence reads over a caller-owned session (the agent runner)."""
    warehouse = build_warehouse_port(session, settings)
    return ReadService(
        runs=SqlRunRepository(session),
        steps=SqlRunStepRepository(session),
        findings=SqlFindingRepository(session),
        waivers=SqlFindingWaiverRepository(session),
        costs=SqlCostEstimateRepository(session),
        architectures=ProjectsArchitectureReader(build_projects_facade(session)),
        artifacts=None,
        versions=VersionsRefAdapter(
            VersionsService(SqlVersionRepository(session), WarehouseReaderAdapter(warehouse))
        ),
    )


def build_sandbox_runner(settings: Settings) -> SandboxRunner:
    """The scan sandbox every job uses: the node (http/temporal) or this host in development."""
    client = get_temporal_client()
    if settings.evidence_sandbox_backend == "http":
        token = settings.execution_scan_token
        return HttpSandbox(
            url=settings.execution_scan_url or "",
            token=token.get_secret_value() if token is not None else "",
            timeout_seconds=settings.execution_scan_timeout_seconds,
        )
    if settings.evidence_sandbox_backend == "execution" and client is not None:
        return TemporalSandbox(
            client,
            actor={"type": "agent", "id": "octopoda-verify", "name": "Octopoda draft verification"},
            task_queue=settings.temporal_task_queue,
            execution_task_queue=settings.execution_task_queue,
            ttl_seconds=settings.evidence_scan_ttl_seconds,
        )
    return LocalSandbox(max_output_bytes=settings.evidence_max_tool_output_bytes)


def build_draft_verifier(settings: Settings) -> DraftVerifier:
    """The sandbox an agent's draft is verified in: the same backend as version scans."""
    return DraftVerifier(
        sandbox=build_sandbox_runner(settings),
        backend=settings.evidence_sandbox_backend,
        plugin_dir=settings.terraform_plugin_dir,
        timeout_seconds=settings.evidence_scan_timeout_seconds,
    )


def build_agent_sandbox(session: AsyncSession, settings: Settings) -> SandboxVerifyBackend:
    warehouse = build_warehouse_port(session, settings)
    exporter = TerraformExporter(
        VersionsSnapshotAdapter(build_version_snapshots(session, settings)),
        CatalogKindAdapter(build_catalog_port(session, settings)),
        drafts=WarehouseDraftGraphs(warehouse),
    )
    return SandboxVerifyBackend(exporter, build_draft_verifier(settings))


def build_knowledge_backend(session: AsyncSession, settings: Settings) -> HybridKnowledge:
    """``search_knowledge``: hybrid pgvector + full-text RAG, the static corpus when empty."""
    embeddings = build_embeddings(settings)
    return HybridKnowledge(
        SqlKnowledgeStore(session),
        LangChainEmbedder(embeddings) if embeddings is not None else None,
        fallback=StaticKnowledge(),
    )


async def run_knowledge_ingest(*, include_catalog: bool = True) -> dict[str, Any]:
    """Ingest the built-in corpus (+ one document per catalog kind); used by the worker activity
    and ``make agents-ingest``. Idempotent."""
    settings = get_settings()
    async with session_scope() as session:
        sources = builtin_sources()
        if include_catalog:
            kinds = CatalogKindsBackend(build_catalog_port(session, settings))
            details = [await kinds.get_kind(str(kind["typeKey"])) for kind in await kinds.list_kinds()]
            sources += catalog_sources([detail for detail in details if detail is not None])
        embeddings = build_embeddings(settings)
        ingestor = KnowledgeIngestor(
            SqlKnowledgeStore(session), LangChainEmbedder(embeddings) if embeddings is not None else None
        )
        stats = await ingestor.ingest(sources)
        await session.commit()
        return stats.to_dict()


def build_agent_tool_backends(session: AsyncSession, settings: Settings) -> ToolBackends:
    """Every tool backend over one session: shared by agent runs and the MCP server."""
    return ToolBackends(
        graph=WarehouseGraphBackend(build_warehouse_port(session, settings)),
        catalog=CatalogKindsBackend(build_catalog_port(session, settings)),
        dsl=DslToolBackend(build_dsl_port(session, settings)),
        evidence=EvidenceToolBackend(
            build_evidence_port(session, settings), build_proposal_impact_service(session, settings)
        ),
        knowledge=build_knowledge_backend(session, settings),
        sync=SyncHealthBackend(build_sync_port(session)),
        sandbox=build_agent_sandbox(session, settings),
        repository=GitHubRepositoryInspector(),
        bound_repository=GitBoundRepository(
            BoundRepositorySnapshots(sources=build_repo_sources(settings), store=SqlGitStore)
        ),
        terraform_plans=build_agent_terraform_plans(session, settings),
    )


def build_agent_terraform_plans(session: AsyncSession, settings: Settings) -> TerraformPlanAdapter:
    """The A10 planner's backend: generation plans + the sandbox's generation gate."""
    warehouse = build_warehouse_port(session, settings)
    service = build_terraform_plan_service(
        session,
        VersionsSnapshotAdapter(build_version_snapshots(session, settings)),
        build_catalog_port(session, settings),
        warehouse,
    )
    return TerraformPlanAdapter(service, build_draft_verifier(settings))


def build_agent_tools_port(session: AsyncSession, settings: Settings) -> AgentToolsPort:
    """The agents' tool layer as a port (the MCP server's backend)."""
    return ToolGateway(build_agent_tool_backends(session, settings), SqlToolCallRepository(session))


def build_agent_stores(session: AsyncSession, settings: Settings) -> RunStores:
    return RunStores(
        sessions=SqlAgentSessionRepository(session),
        messages=SqlAgentMessageRepository(session),
        runs=SqlAgentRunRepository(session),
        tool_calls=SqlToolCallRepository(session),
        backends=build_agent_tool_backends(session, settings),
        audit=build_audit_service(session),
        llm_calls=SqlLlmCallRepository(session),
    )


def build_agent_runner(settings: Settings, *, checkpointer: Any | None = None) -> AgentRunner:
    return AgentRunner(
        runtime=build_agent_runtime(settings, checkpointer=checkpointer),
        sessions=session_scope,
        stores=lambda session: build_agent_stores(session, settings),
        timeout_seconds=settings.agents_run_timeout_seconds,
        step_delay_ms=settings.agents_step_delay_ms,
        sandbox_quota=settings.agents_sandbox_calls_per_run,
    )


def get_agent_runner(settings: AppSettings) -> AgentRunner:
    return build_agent_runner(settings)


AgentRunnerDep = Annotated[AgentRunner, Depends(get_agent_runner)]


def build_run_launcher(settings: Settings) -> RunLauncher:
    """Durable (Temporal ``AgentRunWorkflow``) when enabled and connected, else in-process."""
    client = get_temporal_client()
    if settings.agents_durable and settings.agents_runtime == "langgraph" and client is not None:
        return TemporalLauncher(client, settings)
    return InProcessLauncher(build_agent_runner(settings))


def get_run_launcher(settings: AppSettings) -> RunLauncher:
    return build_run_launcher(settings)


RunLauncherDep = Annotated[RunLauncher, Depends(get_run_launcher)]


async def close_unanswered_run(run_id: UUID) -> None:
    """An interrupted run nobody answered in time: close it so the session is usable again."""
    async with session_scope() as session:
        runs = SqlAgentRunRepository(session)
        sessions = SqlAgentSessionRepository(session)
        run = await runs.get(run_id)
        if run is None or run.status != AgentRunStatus.INTERRUPTED:
            return
        run.status = AgentRunStatus.FAILED
        run.error = {"code": "OCTO_AGENT_408_NO_ANSWER", "message": "Nobody answered the agent's question"}
        run.finished_at = utcnow()
        await runs.update(run)
        agent_session = await sessions.get(run.session_id)
        if agent_session is not None and agent_session.status == SessionStatus.WAITING:
            agent_session.status = SessionStatus.ACTIVE
            await sessions.update(agent_session)
        await session.commit()


def get_agent_service(session: WriteSession, settings: AppSettings) -> AgentService:
    return build_agent_service(session, settings)


def build_agent_service(session: AsyncSession, settings: Settings) -> AgentService:
    return AgentService(
        session,
        sessions=SqlAgentSessionRepository(session),
        messages=SqlAgentMessageRepository(session),
        runs=SqlAgentRunRepository(session),
        tool_calls=SqlToolCallRepository(session),
        runtime=build_agent_runtime(settings),
        stale_after_seconds=settings.agents_run_timeout_seconds + 60,
        durable=build_run_launcher(settings).durable,
    )


AgentServiceDep = Annotated[AgentService, Depends(get_agent_service)]


@dataclass(frozen=True, slots=True)
class ResolvedAgentSession:
    """``{session}`` plus the caller, resolved against the session's organization."""

    actor: ActorContext
    session: AgentSession


async def get_agent_session_context(
    session: Annotated[str, Path(min_length=1, max_length=64, description="Agent session id (ses_…)")],
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    service: AgentServiceDep,
) -> ResolvedAgentSession:
    session_id = _decode_or_404(session, IdPrefix.SESSION, AGENT_NOT_FOUND, "Session")
    found = await service.load_session(session_id)
    if found is None:
        raise NotFoundError("Session not found", code=AGENT_NOT_FOUND)
    actor = await _resolve_org_actor(
        identity, principal, found.org_id, error_code=AGENT_NOT_FOUND, what="Session"
    )
    return ResolvedAgentSession(actor=actor, session=found)


AgentSessionContext = Annotated[ResolvedAgentSession, Depends(get_agent_session_context)]


@dataclass(frozen=True, slots=True)
class ResolvedAgentRun:
    actor: ActorContext
    session: AgentSession
    run: AgentRun


async def get_agent_run_context(
    run: Annotated[str, Path(min_length=1, max_length=64, description="Agent run id (agr_…)")],
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    service: AgentServiceDep,
) -> ResolvedAgentRun:
    run_id = _decode_or_404(run, IdPrefix.AGENT_RUN, AGENT_NOT_FOUND, "Run")
    found_run = await service.load_run(run_id)
    found = await service.load_session(found_run.session_id) if found_run is not None else None
    if found_run is None or found is None:
        raise NotFoundError("Run not found", code=AGENT_NOT_FOUND)
    actor = await _resolve_org_actor(
        identity, principal, found.org_id, error_code=AGENT_NOT_FOUND, what="Run"
    )
    return ResolvedAgentRun(actor=actor, session=found, run=found_run)


AgentRunContext = Annotated[ResolvedAgentRun, Depends(get_agent_run_context)]


# --- mcp ---------------------------------------------------------------------------------------


@dataclass(slots=True)
class _ArchitectureResolver:
    """``arc_…`` → the caller's actor in that architecture's org (``None`` when not visible)."""

    principal: Principal
    identity: IdentityService
    projects: ProjectsService

    async def resolve(self, architecture: str) -> McpArchitectureTarget | None:
        try:
            resolved = await resolve_architecture_access(
                self.principal, self.identity, self.projects, architecture
            )
        except NotFoundError:
            return None
        return McpArchitectureTarget(
            actor=resolved.actor,
            org_id=resolved.project.org_id,
            project_id=resolved.project.id,
            architecture_id=resolved.architecture.id,
            slug=resolved.architecture.slug,
        )


@dataclass(slots=True)
class _ArchitectureCatalog:
    """``list_architectures``: every org the caller can read, with its non-archived architectures.

    A token sees its bound org (and only its pinned projects); a person sees every membership. The
    directory query is tenant-filtered, so a caller can never enumerate another organization.
    """

    principal: Principal
    identity: IdentityService
    directory: SqlProjectsDirectory

    async def list_visible(self, principal: Principal) -> list[McpOrganizationArchitectures]:
        organizations: list[tuple[Any, list[UUID] | None]] = []
        if principal.token_org_id is not None:
            organization = await self.identity.get_organization(principal.token_org_id)
            if organization is not None:
                organizations.append((organization, principal.project_ids))
        elif principal.user_id is not None:
            organizations.extend(
                (view.organization, None) for view in await self.identity.memberships_for(principal.user_id)
            )
        listings: list[McpOrganizationArchitectures] = []
        for organization, project_ids in organizations:
            rows = await self.directory.org_architectures(organization.id, project_ids=project_ids)
            listings.append(
                McpOrganizationArchitectures(
                    org_id=organization.id,
                    slug=organization.slug,
                    name=organization.name,
                    architectures=tuple(
                        McpArchitectureSummary(
                            architecture_id=encode(IdPrefix.ARCHITECTURE, row.architecture_id),
                            name=row.name,
                            project_id=encode(IdPrefix.PROJECT, row.project_id),
                            project_name=row.project_name,
                            region=row.region,
                            environment=str(row.environment),
                        )
                        for row in rows
                    ),
                )
            )
        return listings


@dataclass(slots=True)
class _ProposalCache:
    """``propose_changes`` replay: the request's transaction and the shared idempotency table.

    The key is a hash of actor + graph base + title + ops, kept for an hour. A retried tool call
    returns the first proposal; a second insert for the same key is ignored (the first wins).
    """

    session: AsyncSession

    async def get(self, org_id: UUID, key: str) -> dict[str, Any] | None:
        record = await idempotency_keys.get_response(
            self.session, org_id=org_id, scope=PROPOSAL_SCOPE, key=key
        )
        return record.response if record is not None and record.response else None

    async def put(self, org_id: UUID, key: str, *, request_hash: str, response: dict[str, Any]) -> None:
        try:
            async with self.session.begin_nested():
                await idempotency_keys.store_response(
                    self.session,
                    org_id=org_id,
                    scope=PROPOSAL_SCOPE,
                    key=key,
                    request_hash=request_hash,
                    response=response,
                    status_code=200,
                    ttl_hours=RETRY_WINDOW_HOURS,
                )
        except IntegrityError:
            return  # a concurrent retry stored first; its proposal is the answer


def get_mcp_service(
    session: WriteSession,
    settings: AppSettings,
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    projects: ProjectsServiceDep,
) -> McpService:
    return McpService(
        AgentToolsProvider(build_agent_tools_port(session, settings)),
        _ArchitectureResolver(principal, identity, projects),
        _ArchitectureCatalog(principal, identity, SqlProjectsDirectory(session)),
        build_audit_service(session),
        McpSettings(
            disabled_tools=frozenset(settings.mcp_disabled_tools),
            calls_per_minute=settings.mcp_calls_per_minute,
        ),
        proposals=_ProposalCache(session),
        limiter=RedisRateLimiter(get_redis(), MemoryRateLimiter()),
    )


McpServiceDep = Annotated[McpService, Depends(get_mcp_service)]


# --- insights (org dashboards) ----------------------------------------------------------------


def get_insights_service(session: WriteSession) -> InsightsService:
    """Read models over every module's batched stats port. Shares the write session because the
    evidence read evaluates waiver expiry first, as the findings API does."""
    return InsightsService(
        directory=ProjectsDirectoryAdapter(SqlProjectsDirectory(session)),
        versions=VersionStatsAdapter(SqlVersionStats(session)),
        evidence=EvidenceStatsAdapter(SqlEvidenceStats(session)),
        proposals=ProposalStatsAdapter(SqlProposalStats(session)),
        sync=SyncHealthAdapter(build_sync_service(session)),
        pricing=PricedRegionsAdapter(CostService(SqlSkuRepository(session))),
        activity=RecentActivityAdapter(SqlRecentActivity(session)),
    )


InsightsServiceDep = Annotated[InsightsService, Depends(get_insights_service)]

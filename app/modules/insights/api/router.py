"""Insights routes: read-only org dashboards (overview, architectures, cost, security) and the
per-version cost trend of one architecture. Mounted under the API version prefix."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import ArchitectureContext, InsightsServiceDep, OrgContext
from app.core.errors import NotFoundError
from app.core.ids import IdPrefix, decode
from app.modules.insights.api.schemas import (
    ArchitectureListOut,
    ArchitectureSummaryOut,
    CostHistoryOut,
    CostSummaryOut,
    OverviewOut,
    SecuritySummaryOut,
)
from app.modules.insights.application.policy import ERROR_NOT_FOUND
from app.modules.insights.application.services import HISTORY_MAX, ArchitectureFilter

router = APIRouter(tags=["insights"])


@router.get(
    "/orgs/{org}/architectures",
    response_model=ArchitectureListOut,
    response_model_by_alias=True,
    summary="Every active architecture of an org with latest version, cost, findings and health",
)
async def list_org_architectures(
    ctx: OrgContext,
    service: InsightsServiceDep,
    project_id: Annotated[str | None, Query(alias="projectId", max_length=64)] = None,
    environment: Annotated[str | None, Query(max_length=16)] = None,
    region: Annotated[str | None, Query(max_length=32)] = None,
) -> ArchitectureListOut:
    project = None
    if project_id:
        try:
            project = decode(project_id, IdPrefix.PROJECT)
        except ValueError as exc:
            raise NotFoundError("Project not found", code=ERROR_NOT_FOUND) from exc
    rows = await service.architectures(
        ctx, ArchitectureFilter(project_id=project, environment=environment, region=region)
    )
    return ArchitectureListOut(data=[ArchitectureSummaryOut.of(row) for row in rows])


@router.get(
    "/orgs/{org}/overview",
    response_model=OverviewOut,
    response_model_by_alias=True,
    summary="Org dashboard: counts, monthly cost, findings, health and recent activity (admins)",
)
async def get_org_overview(ctx: OrgContext, service: InsightsServiceDep) -> OverviewOut:
    return OverviewOut.of(await service.overview(ctx))


@router.get(
    "/orgs/{org}/cost-summary",
    response_model=CostSummaryOut,
    response_model_by_alias=True,
    summary="Org monthly cost from saved estimates, by environment, region, project and category",
)
async def get_org_cost_summary(ctx: OrgContext, service: InsightsServiceDep) -> CostSummaryOut:
    return CostSummaryOut.of(await service.cost_summary(ctx))


@router.get(
    "/orgs/{org}/security-summary",
    response_model=SecuritySummaryOut,
    response_model_by_alias=True,
    summary="Org findings by severity and architecture, top rules and waivers expiring soon",
)
async def get_org_security_summary(ctx: OrgContext, service: InsightsServiceDep) -> SecuritySummaryOut:
    return SecuritySummaryOut.of(await service.security_summary(ctx))


@router.get(
    "/architectures/{architecture}/cost-history",
    response_model=CostHistoryOut,
    response_model_by_alias=True,
    summary="Saved monthly estimate of each recent version (oldest first)",
)
async def get_cost_history(
    resolved: ArchitectureContext,
    service: InsightsServiceDep,
    limit: Annotated[int | None, Query(ge=1, le=HISTORY_MAX)] = None,
) -> CostHistoryOut:
    history = await service.cost_history(
        resolved.actor,
        project_id=resolved.project.id,
        architecture_id=resolved.architecture.id,
        limit=limit,
    )
    return CostHistoryOut.of(history)

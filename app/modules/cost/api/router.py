"""FastAPI routes for the cost module.

- ``POST /cost/estimates``: price a plain list of services (+ optional connections).
- ``POST /architectures/{architecture}/cost-estimate``: price a stored architecture's live graph.
- ``POST /architectures/{architecture}/cost-scenario``: what-if levers; nothing is saved.
- ``POST /architectures/{architecture}/cost-scenario/apply``: usage levers → saved assumptions,
  config levers → a proposal a person accepts.
- ``GET /cost/profiles``: the workload presets the UI offers.

Estimates are computed on request from prices already in Postgres (no external calls).
"""

from typing import Annotated

from fastapi import APIRouter, Body

from app.api.deps import (
    ArchitectureContext,
    ArchitectureCostServiceDep,
    CostServiceDep,
    PrincipalDep,
    ScenarioCostServiceDep,
)
from app.core.ids import IdPrefix, encode
from app.modules.cost.api import schemas
from app.modules.cost.application.bedrock_models import MODELS
from app.modules.cost.application.usage import PROFILES

router = APIRouter(tags=["cost"])


@router.get(
    "/cost/profiles",
    response_model=list[schemas.UsageProfileOut],
    response_model_by_alias=True,
    summary="Workload presets used when real traffic is unknown",
)
async def list_profiles(_: PrincipalDep) -> list[schemas.UsageProfileOut]:
    return [schemas.UsageProfileOut.of(profile) for profile in PROFILES.values()]


@router.get(
    "/cost/models",
    response_model=list[schemas.BedrockModelOut],
    response_model_by_alias=True,
    summary="Sample Bedrock models for the optional model-inference estimate",
)
async def list_models(_: PrincipalDep) -> list[schemas.BedrockModelOut]:
    return [
        schemas.BedrockModelOut(
            id=model.id,
            label=model.label,
            input_per_million=round(model.input_per_token * 1_000_000, 6),
            output_per_million=round(model.output_per_token * 1_000_000, 6),
        )
        for model in MODELS.values()
    ]


@router.post(
    "/cost/estimates",
    response_model=schemas.EstimateOut,
    response_model_by_alias=True,
    summary="Estimate monthly cost (incl. hidden costs) for a list of services",
)
async def estimate(
    body: schemas.EstimateIn,
    _: PrincipalDep,
    service: CostServiceDep,
) -> schemas.EstimateOut:
    return schemas.EstimateOut.of(await service.estimate(body.to_domain()))


@router.post(
    "/architectures/{architecture}/cost-estimate",
    response_model=schemas.EstimateOut,
    response_model_by_alias=True,
    summary="Estimate monthly cost (incl. hidden costs) for an architecture's live graph",
)
async def estimate_architecture(
    resolved: ArchitectureContext,
    service: ArchitectureCostServiceDep,
    body: Annotated[schemas.ArchitectureEstimateIn | None, Body()] = None,
) -> schemas.EstimateOut:
    request = body or schemas.ArchitectureEstimateIn()
    architecture = resolved.architecture
    result = await service.estimate_architecture(
        resolved.actor,
        org_id=architecture.org_id,
        project_id=architecture.project_id,
        architecture_id=architecture.id,
        provider=architecture.provider,
        region=request.region or architecture.region,
        profile=request.profile,
        usage_overrides=request.usage_overrides,
        service_usage=request.service_usage,
    )
    return schemas.EstimateOut.of(result)


@router.post(
    "/architectures/{architecture}/cost-scenario",
    response_model=schemas.CostScenarioOut,
    response_model_by_alias=True,
    summary="What-if: turn cost levers and get the breakdown, sensitivity, tornado and range",
)
async def cost_scenario(
    resolved: ArchitectureContext,
    service: ArchitectureCostServiceDep,
    body: Annotated[schemas.CostScenarioIn | None, Body()] = None,
) -> schemas.CostScenarioOut:
    request = body or schemas.CostScenarioIn()
    architecture = resolved.architecture
    result = await service.cost_scenario(
        resolved.actor,
        org_id=architecture.org_id,
        project_id=architecture.project_id,
        architecture_id=architecture.id,
        provider=architecture.provider,
        region=request.region or architecture.region,
        profile=request.profile,
        changes=request.changes.to_domain(),
        sensitivity=[(item.service_id or "", item.lever) for item in request.sensitivity],
        tornado=request.tornado,
        tornado_limit=request.tornado_limit,
        include_range=request.range,
        range_factors=request.factors(),
    )
    return schemas.CostScenarioOut.of(result)


@router.post(
    "/architectures/{architecture}/cost-scenario/apply",
    response_model=schemas.ApplyScenarioOut,
    response_model_by_alias=True,
    summary="Apply a cost scenario: save usage levers as assumptions, propose config levers",
)
async def apply_cost_scenario(
    resolved: ArchitectureContext,
    service: ScenarioCostServiceDep,
    body: schemas.ApplyScenarioIn,
) -> schemas.ApplyScenarioOut:
    architecture = resolved.architecture
    applied = await service.apply_scenario(
        resolved.actor,
        org_id=architecture.org_id,
        project_id=architecture.project_id,
        architecture_id=architecture.id,
        provider=architecture.provider,
        region=body.region or architecture.region,
        changes=body.changes.to_domain(),
        profile=body.profile,
        title=body.title,
    )
    proposal = applied.proposal
    return schemas.ApplyScenarioOut(
        assumptions_saved=applied.assumptions_saved,
        proposal_id=encode(IdPrefix.PROPOSAL, proposal.proposal_id) if proposal else None,
        change_set_id=encode(IdPrefix.CHANGE_SET, proposal.change_set_id) if proposal else None,
    )

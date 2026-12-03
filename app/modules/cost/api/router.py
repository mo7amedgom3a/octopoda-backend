"""FastAPI routes for the cost module.

- ``POST /cost/estimates``: price a plain list of services (+ optional connections).
- ``POST /architectures/{architecture}/cost-estimate``: price a stored architecture's live graph.
- ``GET /cost/profiles``: the workload presets the UI offers.

Estimates are computed on request from prices already in Postgres (no external calls).
"""

from typing import Annotated

from fastapi import APIRouter, Body

from app.api.deps import ArchitectureContext, ArchitectureCostServiceDep, CostServiceDep, PrincipalDep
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

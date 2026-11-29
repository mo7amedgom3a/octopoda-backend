"""FastAPI APIRouter for ui_schema: the canvas document and the inspector form schema."""

from typing import Annotated

from fastapi import APIRouter, Path, Query

from app.api.deps import ArchitectureContext, ViewServiceDep
from app.core.ids import IdPrefix, encode
from app.modules.ui_schema.api import schemas
from app.modules.ui_schema.application.policy import ViewScope

router = APIRouter(tags=["ui_schema"])

ViewParam = Annotated[str, Query(max_length=64, description="Named view (default: 'default')")]
KindPath = Annotated[str, Path(min_length=1, max_length=128, description="Catalog type key")]


@router.get(
    "/architectures/{architecture}/view",
    response_model=schemas.ViewOut,
    response_model_by_alias=True,
    summary="Canvas view: DynamicComponent tree + connections at the head revision",
)
async def get_view(
    resolved: ArchitectureContext,
    service: ViewServiceDep,
    *,
    view: ViewParam = "default",
) -> schemas.ViewOut:
    result = await service.view(resolved.actor, _scope(resolved), view_id=view)
    return schemas.ViewOut(
        architecture_id=encode(IdPrefix.ARCHITECTURE, result.architecture_id),
        view_id=result.view_id,
        revision=result.revision,
        components=[schemas.DynamicComponentOut.model_validate(item) for item in result.components],
        connections=[schemas.ConnectionOut.model_validate(item) for item in result.connections],
        viewport=result.viewport,
    )


@router.get(
    "/architectures/{architecture}/view/kinds/{kind}",
    response_model=schemas.FormSchemaOut,
    response_model_by_alias=True,
    summary="Inspector form schema for one kind (config JSON Schema + field hints)",
)
async def get_form_schema(
    resolved: ArchitectureContext,
    service: ViewServiceDep,
    kind: KindPath,
) -> schemas.FormSchemaOut:
    schema = await service.form_schema(resolved.actor, _scope(resolved), kind)
    return schemas.FormSchemaOut.model_validate(schema)


def _scope(resolved: ArchitectureContext) -> ViewScope:
    return ViewScope(
        org_id=resolved.actor.org_id,
        project_id=resolved.project.id,
        architecture_id=resolved.architecture.id,
    )

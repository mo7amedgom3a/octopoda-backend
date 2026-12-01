"""FastAPI APIRouter for ui_schema: the canvas document and the inspector form schema."""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Header, Path, Query, Response
from fastapi.responses import JSONResponse

from app.api.deps import ActionServiceDep, ArchitectureContext, ViewServiceDep
from app.core.errors import NotFoundError
from app.core.ids import IdPrefix, decode, encode
from app.modules.ui_schema.api import action_schemas, schemas
from app.modules.ui_schema.application.actions import ActionRequest
from app.modules.ui_schema.application.policy import ERROR_NOT_FOUND, ViewScope

router = APIRouter(tags=["ui_schema"])

ViewParam = Annotated[str, Query(max_length=64, description="Named view (default: 'default')")]
LayoutModeParam = Annotated[
    Literal["auto", "stored"],
    Query(description="auto = backend-packed geometry (default); stored = legacy stored positions"),
]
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
    response: Response,
    *,
    view: ViewParam = "default",
    layout: LayoutModeParam = "auto",
) -> schemas.ViewOut:
    result = await service.view(resolved.actor, _scope(resolved), view_id=view, layout_mode=layout)
    if result.layout_hash is not None:
        response.headers["ETag"] = f'"{result.layout_hash}"'
    return schemas.ViewOut(
        schema_version=result.schema_version,
        architecture_id=encode(IdPrefix.ARCHITECTURE, result.architecture_id),
        view_id=result.view_id,
        revision=result.revision,
        layout_mode=result.layout_mode,
        layout_revision=result.layout_revision,
        layout_hash=result.layout_hash,
        bounds=result.bounds,
        components=[schemas.DynamicComponentOut.model_validate(item) for item in result.components],
        connections=[schemas.ConnectionOut.model_validate(item) for item in result.connections],
        viewport=result.viewport,
        diagnostics=[schemas.ViewDiagnosticOut.model_validate(item) for item in result.diagnostics],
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


@router.post(
    "/architectures/{architecture}/ui/actions",
    response_model=action_schemas.ActionsOut,
    response_model_by_alias=True,
    summary="Canvas actions → one change set (origin canvas) + layout moves; dryRun validates only",
    responses={
        400: {"description": "An action or the change set is invalid — see issues[].actionIndex"},
        409: {"description": "Stale baseRevision or a field conflict"},
    },
)
async def dispatch_actions(
    resolved: ArchitectureContext,
    body: action_schemas.ActionsIn,
    service: ActionServiceDep,
    idempotency_key: Annotated[
        str | None,
        Header(alias="Idempotency-Key", max_length=255, description="Required to apply (not for dryRun)"),
    ] = None,
) -> action_schemas.ActionsOut | JSONResponse:
    result = await service.dispatch(
        resolved.actor,
        _scope(resolved),
        ActionRequest(
            base_revision=body.base_revision,
            actions=body.to_domain(),
            dry_run=body.dry_run,
            view_id=body.view_id,
            idempotency_key=idempotency_key,
        ),
        archived=resolved.architecture.archived_at is not None,
    )
    out = action_schemas.ActionsOut.of(result)
    if result.http_status != 200:  # noqa: PLR2004
        # A stored rejection still commits (the change set row is the audit trail): return, not raise.
        return JSONResponse(
            status_code=result.http_status, content=out.model_dump(by_alias=True, mode="json")
        )
    return out


@router.get(
    "/architectures/{architecture}/components/{component}/ui",
    summary="Component record for the inspector: config, form, provenance, connections, badges, actions",
)
async def component_record(
    resolved: ArchitectureContext,
    service: ActionServiceDep,
    component: Annotated[str, Path(min_length=1, max_length=64, description="Component public id (cmp_…)")],
) -> dict[str, Any]:
    try:
        component_id = decode(component, IdPrefix.COMPONENT)
    except ValueError as exc:
        raise NotFoundError("Component not found", code=ERROR_NOT_FOUND) from exc
    record = await service.component_record(resolved.actor, _scope(resolved), component_id)
    return action_schemas.public_record(record)


def _scope(resolved: ArchitectureContext) -> ViewScope:
    return ViewScope(
        org_id=resolved.actor.org_id,
        project_id=resolved.project.id,
        architecture_id=resolved.architecture.id,
    )

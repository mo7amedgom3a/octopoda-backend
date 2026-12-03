"""FastAPI routes for the terraform module (import today, export in Phase C).

Handlers stay thin: resolve the caller's architecture, call one service method, map to the response
schema. The import row is committed **before** the job is enqueued so the runner can load it.
"""

from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Form, Header, Query, Response, UploadFile, status

from app.api.deps import (
    ArchitectureContext,
    ExportContext,
    ExportServiceDep,
    IdentityServiceDep,
    ImportContext,
    ImportServiceDep,
    PrincipalDep,
    ProjectsServiceDep,
    TerraformPortDep,
    resolve_architecture_access,
)
from app.core.db.unit_of_work import WriteSession
from app.core.errors import NotFoundError
from app.core.ids import IdPrefix, decode, encode
from app.modules.terraform.api import schemas
from app.modules.terraform.application.dto import ExportJobView, ImportJobView
from app.modules.terraform.application.policy import ERROR_NOT_FOUND, require_read
from app.shared.pagination import DEFAULT_LIMIT, MAX_LIMIT

router = APIRouter(tags=["terraform"])

IdempotencyKey = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
        description="Same key + same bytes replays the job; different bytes is a 409",
    ),
]
LimitParam = Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Page size")]


@router.post(
    "/projects/{project}/imports",
    response_model=schemas.ImportJobOut,
    response_model_by_alias=True,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a Terraform plan import (multipart plan.json; Idempotency-Key required)",
)
async def start_import(  # noqa: PLR0917 - one parameter per HTTP input
    project: str,
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    projects: ProjectsServiceDep,
    service: ImportServiceDep,
    session: WriteSession,
    idempotency_key: IdempotencyKey,
    architecture: Annotated[str, Form(min_length=1, max_length=64)],
    file: Annotated[UploadFile, File(description="`terraform show -json` output")],
) -> schemas.ImportJobOut:
    resolved = await resolve_architecture_access(principal, identity, projects, architecture)
    project_id = _decode(project, IdPrefix.PROJECT)
    if resolved.project.id != project_id:
        raise NotFoundError("Architecture not found", code=ERROR_NOT_FOUND)
    payload = await file.read()
    created = await service.create(
        resolved.actor,
        project_id=project_id,
        architecture_id=resolved.architecture.id,
        filename=file.filename,
        payload=payload,
        idempotency_key=idempotency_key,
    )
    await session.commit()  # the runner loads the row in its own session
    await service.enqueue(created)
    view = await service.get(resolved.actor, created.job.id)
    return _import_out(view)


@router.get(
    "/architectures/{architecture}/imports",
    response_model=schemas.ImportJobPageOut,
    response_model_by_alias=True,
    summary="Import history of one architecture, newest first",
)
async def list_imports(
    resolved: ArchitectureContext,
    service: ImportServiceDep,
    *,
    limit: LimitParam = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> schemas.ImportJobPageOut:
    page = await service.list_imports(
        resolved.actor,
        project_id=resolved.project.id,
        architecture_id=resolved.architecture.id,
        cursor=cursor,
        limit=limit,
    )
    return schemas.ImportJobPageOut(
        data=[_import_out(view) for view in page.data], next_cursor=page.next_cursor
    )


@router.get(
    "/imports/{import_id}",
    response_model=schemas.ImportJobOut,
    response_model_by_alias=True,
    summary="Read one import job: status, coverage, unmapped kinds and the resulting proposal",
)
async def get_import(context: ImportContext, service: ImportServiceDep) -> schemas.ImportJobOut:
    view = await service.get(context.actor, context.job.id)
    return _import_out(view)


@router.get(
    "/imports/{import_id}/logs",
    response_model=schemas.ImportLogPageOut,
    response_model_by_alias=True,
    summary="Import progress log, derived from the job.progress outbox rows",
)
async def import_logs(
    context: ImportContext,
    service: ImportServiceDep,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> schemas.ImportLogPageOut:
    page = await service.logs(context.actor, context.job.id, cursor=cursor, limit=limit)
    return schemas.ImportLogPageOut(
        data=[
            schemas.ImportLogEntryOut(at=entry.at, type=entry.event_type, payload=entry.payload)
            for entry in page.data
        ],
        next_cursor=page.next_cursor,
    )


def _import_out(view: ImportJobView) -> schemas.ImportJobOut:
    return schemas.ImportJobOut(
        id=encode(IdPrefix.IMPORT, view.id),
        architecture_id=encode(IdPrefix.ARCHITECTURE, view.architecture_id),
        project_id=encode(IdPrefix.PROJECT, view.project_id),
        status=view.status,
        coverage=schemas.coverage_out(view.coverage),
        unmapped=schemas.unmapped_out(view.unmapped),
        redaction_count=view.redaction_count,
        change_set_id=(
            None if view.change_set_id is None else encode(IdPrefix.CHANGE_SET, view.change_set_id)
        ),
        proposal_id=(None if view.proposal_id is None else encode(IdPrefix.PROPOSAL, view.proposal_id)),
        error=view.error,
        created_at=view.created_at,
        started_at=view.started_at,
        finished_at=view.finished_at,
    )


def _decode(value: str, prefix: IdPrefix) -> UUID:
    try:
        return decode(value, prefix)
    except ValueError as exc:
        raise NotFoundError("Project not found", code=ERROR_NOT_FOUND) from exc


@router.post(
    "/architectures/{architecture}/versions/{version}/exports",
    response_model=schemas.ExportJobOut,
    response_model_by_alias=True,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a deterministic HCL export of one version (Idempotency-Key required)",
)
async def start_export(  # noqa: PLR0917 - one parameter per HTTP input
    architecture: str,
    version: str,
    body: schemas.StartExportIn,
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    projects: ProjectsServiceDep,
    service: ExportServiceDep,
    session: WriteSession,
    idempotency_key: IdempotencyKey,
) -> schemas.ExportJobOut:
    resolved = await resolve_architecture_access(principal, identity, projects, architecture)
    version_id = _decode(version, IdPrefix.VERSION)
    created = await service.start(
        resolved.actor,
        architecture_id=resolved.architecture.id,
        version_id=version_id,
        target=body.target,
        idempotency_key=idempotency_key,
        project_id=resolved.project.id,
    )
    await session.commit()
    await service.enqueue(created)
    view = await service.get(resolved.actor, created.job.id)
    return _export_out(view)


@router.get(
    "/architectures/{architecture}/exports",
    response_model=schemas.ExportJobPageOut,
    response_model_by_alias=True,
    summary="Export history of one architecture, newest first",
)
async def list_exports(
    resolved: ArchitectureContext,
    service: ExportServiceDep,
    *,
    limit: LimitParam = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> schemas.ExportJobPageOut:
    page = await service.list_exports(
        resolved.actor,
        project_id=resolved.project.id,
        architecture_id=resolved.architecture.id,
        cursor=cursor,
        limit=limit,
    )
    return schemas.ExportJobPageOut(
        data=[_export_out(view) for view in page.data], next_cursor=page.next_cursor
    )


@router.get(
    "/architectures/{architecture}/versions/{version}/terraform",
    response_model=schemas.HclModuleOut,
    response_model_by_alias=True,
    summary="Render the Terraform module of a version for preview (read-only, no job)",
)
async def preview_terraform(  # noqa: PLR0917 - one parameter per HTTP input
    architecture: str,
    version: str,
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    projects: ProjectsServiceDep,
    render: TerraformPortDep,
) -> schemas.HclModuleOut:
    resolved = await resolve_architecture_access(principal, identity, projects, architecture)
    require_read(resolved.actor)
    try:
        version_id = decode(version, IdPrefix.VERSION)
    except ValueError as exc:
        raise NotFoundError("Version not found", code=ERROR_NOT_FOUND) from exc
    module = await render.render(
        resolved.actor.org_id, resolved.architecture.id, version_id, target="terraform"
    )
    if module is None:
        raise NotFoundError("Version not found", code=ERROR_NOT_FOUND)
    return schemas.HclModuleOut(
        version_id=encode(IdPrefix.VERSION, module.version_id),
        seq=module.seq,
        target="terraform",
        files=[
            schemas.HclFileOut(path=path, content=content) for path, content in sorted(module.files.items())
        ],
        diagnostics=[schemas.HclDiagnosticOut(**asdict(diagnostic)) for diagnostic in module.diagnostics],
        bundle_hash=module.bundle_hash,
        components=module.components,
    )


@router.get(
    "/exports/{export_id}",
    response_model=schemas.ExportJobOut,
    response_model_by_alias=True,
    summary="Read one export job: status, bundle hash, diagnostics and a download URL",
)
async def get_export(context: ExportContext, service: ExportServiceDep) -> schemas.ExportJobOut:
    view = await service.get(context.actor, context.job.id)
    return _export_out(view)


@router.get(
    "/exports/{export_id}/artifact",
    response_class=Response,
    summary="Download the exported module zip (auth required; S3 presigns, local streams)",
)
async def export_artifact(context: ExportContext, service: ExportServiceDep) -> Response:
    bundle = await service.artifact(context.actor, context.job.id)
    return Response(
        content=bundle,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="export-{context.job.id}.zip"',
            "Content-Length": str(len(bundle)),
        },
    )


def _export_out(view: ExportJobView) -> schemas.ExportJobOut:
    return schemas.ExportJobOut(
        id=encode(IdPrefix.EXPORT, view.id),
        architecture_id=encode(IdPrefix.ARCHITECTURE, view.architecture_id),
        version_id=encode(IdPrefix.VERSION, view.version_id),
        target=view.target,
        status=view.status,
        bundle_hash=view.bundle_hash,
        diagnostics=view.diagnostics,
        download_url=view.download_url,
        created_at=view.created_at,
        finished_at=view.finished_at,
    )

"""Import use cases: create (validate, replay, persist), read, progress log, enqueue.

The service never writes graph tables: the runner proposes through the warehouse port. The plan is
sanitized *before* it is hashed, stored or proposed, and a credential that survived sanitization
turns the job into ``quarantined`` instead of a stored payload.
"""

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.db import idempotency as keys
from app.core.errors import ConflictError, NotFoundError, OctopodaError
from app.core.ids import IdPrefix, decode, encode
from app.core.temporal.client import get_temporal_client
from app.modules.terraform.application.dto import (
    ExportJobPage,
    ExportJobView,
    ImportJobPage,
    ImportJobView,
    JobLogEntry,
    JobLogPage,
)
from app.modules.terraform.application.errors import InvalidPlanError, InvalidTargetError
from app.modules.terraform.application.export_runner import (
    ExportRunner,
    start_export_in_process,
)
from app.modules.terraform.application.policy import (
    ERROR_ARTIFACT,
    ERROR_CURSOR,
    ERROR_IDEMPOTENCY,
    ERROR_NOT_FOUND,
    ensure_project_visible,
    require_import,
    require_read,
)
from app.modules.terraform.application.runner import ImportRunner, start_in_process
from app.modules.terraform.application.sanitizer import sanitize_plan
from app.modules.terraform.domain.entities import ExportJob, ImportJob
from app.modules.terraform.domain.repositories import ExportJobRepository, ImportJobRepository
from app.modules.terraform.domain.value_objects import (
    Coverage,
    ExportTarget,
    IacFormat,
    ImportSource,
    JobStatus,
    SourceFile,
)
from app.modules.terraform.ports.outbound import (
    ArtifactRef,
    ArtifactStore,
    VersionSnapshots,
    WarehouseProposals,
)
from app.shared.audit import AuditAction, AuditEntry, AuditTrail, NullAuditTrail
from app.shared.authz import ActorContext
from app.shared.pagination import CursorKey, clamp_limit, decode_cursor, encode_cursor
from app.shared.sync import NullSyncReporter, SyncComponent, SyncReporter, SyncStart

if TYPE_CHECKING:  # pragma: no cover - import only for typing
    from temporalio.client import Client

log = logging.getLogger(__name__)

MAX_IDEMPOTENCY_KEY = 255


def export_attempt_key(job_id: UUID) -> str:
    """The Sync Health attempt key of an export job (opened here, closed by the runner)."""
    return f"export-{job_id}"


@dataclass(frozen=True, slots=True)
class CreatedImport:
    job: ImportJob
    document: dict[str, Any]
    replayed: bool


class ImportService:
    def __init__(
        self,
        session: AsyncSession,
        jobs: ImportJobRepository,
        *,
        runner: ImportRunner,
        artifacts: ArtifactStore,
        settings: Settings,
        warehouse: WarehouseProposals,
        audit: AuditTrail | None = None,
    ) -> None:
        self._session = session
        self._jobs = jobs
        self._runner = runner
        self._artifacts = artifacts
        self._settings = settings
        self._warehouse = warehouse
        self._audit = audit or NullAuditTrail()

    # --- create --------------------------------------------------------------------------------

    async def create(
        self,
        actor: ActorContext,
        *,
        project_id: UUID,
        architecture_id: UUID,
        filename: str | None,
        payload: bytes,
        idempotency_key: str,
    ) -> CreatedImport:
        require_import(actor)
        ensure_project_visible(actor, project_id)
        if not idempotency_key or len(idempotency_key) > MAX_IDEMPOTENCY_KEY:
            raise InvalidPlanError("An Idempotency-Key header (1..255 chars) is required")
        document = _parse_plan(payload)
        request_hash = hashlib.sha256(payload).hexdigest()

        replay = await self._replay(actor, idempotency_key, request_hash)
        if replay is not None:
            return replay

        sanitized = sanitize_plan(document)
        job = ImportJob(
            org_id=actor.org_id,
            project_id=project_id,
            architecture_id=architecture_id,
            source=ImportSource.UPLOAD,
            format=IacFormat.TERRAFORM,
            plan_uri=None,
            files_manifest=[
                SourceFile(
                    path=filename or "plan.json",
                    sha256=request_hash,
                    size_bytes=len(payload),
                )
            ],
            status=JobStatus.QUEUED,
            coverage=Coverage(),
            unmapped=[],
            redaction_count=sanitized.count,
            idempotency_key=idempotency_key,
            requested_by=actor.actor,
        )
        if sanitized.leak is not None:
            job.status = JobStatus.QUARANTINED
            job.error = {
                "code": "OCTO_TF_422_QUARANTINED",
                "message": f"credential pattern survived sanitization: {sanitized.leak}",
            }
        elif self._artifacts.remote:
            stored = await self._artifacts.put_json(f"imports/{job.id}/plan.json", sanitized.document)
            job.plan_uri = stored.uri

        inserted = await self._jobs.insert(job)
        if inserted is None:
            # Lost an insert race on the unique key: the winner's job is the answer.
            replay = await self._replay(actor, idempotency_key, request_hash)
            if replay is None:  # pragma: no cover - the row disappeared in between
                raise ConflictError("The same request is already in progress", code=ERROR_IDEMPOTENCY)
            return replay
        await self._audit.record(
            AuditEntry(
                org_id=actor.org_id,
                actor=actor.actor,
                action=AuditAction.IMPORT_STARTED,
                subject_type="import",
                subject_id=encode(IdPrefix.IMPORT, job.id),
                project_id=project_id,
                architecture_id=architecture_id,
                detail={
                    "file": filename or "plan.json",
                    "sha256": request_hash,
                    "sizeBytes": len(payload),
                    "redactions": sanitized.count,
                    "status": job.status.value,
                },
            )
        )
        return CreatedImport(job=job, document=sanitized.document, replayed=False)

    async def _replay(
        self, actor: ActorContext, idempotency_key: str, request_hash: str
    ) -> CreatedImport | None:
        existing = await self._jobs.get_by_key(actor.org_id, idempotency_key)
        if existing is None:
            return None
        stored = existing.files_manifest[0].sha256 if existing.files_manifest else None
        if stored is not None and stored != request_hash:
            raise ConflictError("This Idempotency-Key was used for a different plan", code=ERROR_IDEMPOTENCY)
        return CreatedImport(job=existing, document={}, replayed=True)

    async def enqueue(self, created: CreatedImport) -> None:
        """Start the job after the row is committed; replay requests never start a second run."""
        if created.replayed or created.job.status != JobStatus.QUEUED:
            return
        client = self._temporal() if self._settings.terraform_temporal_enabled else None
        if client is not None and created.job.plan_uri is not None:
            await client.start_workflow(
                "ImportPlanWorkflow",
                str(created.job.id),
                id=f"import-{created.job.id}",
                task_queue=self._settings.temporal_task_queue,
            )
            return
        start_in_process(self._runner, created.job.id, document=created.document)

    def _temporal(self) -> "Client | None":
        return get_temporal_client()

    # --- read ----------------------------------------------------------------------------------

    async def get(self, actor: ActorContext, job_id: UUID) -> ImportJobView:
        require_read(actor)
        job = await self._load(actor, job_id)
        return await self._view(actor, job)

    async def list_imports(
        self,
        actor: ActorContext,
        *,
        project_id: UUID,
        architecture_id: UUID,
        cursor: str | None,
        limit: int,
    ) -> ImportJobPage:
        """The architecture's imports, newest first (uploads, CI and repository syncs)."""
        require_read(actor)
        ensure_project_visible(actor, project_id)
        page_size = clamp_limit(limit)
        rows = await self._jobs.find(
            actor.org_id,
            architecture_id,
            after=_cursor_key(cursor, IdPrefix.IMPORT),
            limit=page_size + 1,
        )
        page, has_more = rows[:page_size], len(rows) > page_size
        views = [await self._view(actor, job) for job in page]
        next_cursor = (
            encode_cursor(page[-1].created_at, encode(IdPrefix.IMPORT, page[-1].id))
            if has_more and page
            else None
        )
        return ImportJobPage(data=views, next_cursor=next_cursor)

    async def _view(self, actor: ActorContext, job: ImportJob) -> ImportJobView:
        proposal_id = None
        if job.change_set_id is not None:
            reference = await self._warehouse.proposal_for_change_set(actor.org_id, job.change_set_id)
            proposal_id = reference.proposal_id if reference is not None else None
        return ImportJobView(
            id=job.id,
            architecture_id=job.architecture_id,
            project_id=job.project_id,
            status=job.status.value,
            coverage=job.coverage,
            unmapped=job.unmapped,
            redaction_count=job.redaction_count,
            change_set_id=job.change_set_id,
            proposal_id=proposal_id,
            error=job.error,
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
        )

    async def logs(self, actor: ActorContext, job_id: UUID, *, cursor: str | None, limit: int) -> JobLogPage:
        require_read(actor)
        job = await self._load(actor, job_id)
        page_size = clamp_limit(limit)
        after = _cursor_key(cursor, IdPrefix.EVENT)
        rows = await self._jobs.progress(job.org_id, job.id, after=after, limit=page_size + 1)
        page, has_more = rows[:page_size], len(rows) > page_size
        next_cursor = (
            encode_cursor(page[-1][0], encode(IdPrefix.EVENT, page[-1][1])) if has_more and page else None
        )
        return JobLogPage(
            data=[
                JobLogEntry(at=at, event_type=event_type, payload=payload)
                for at, _event_id, event_type, payload in page
            ],
            next_cursor=next_cursor,
        )

    async def _load(self, actor: ActorContext, job_id: UUID) -> ImportJob:
        job = await self._jobs.get(job_id)
        if job is None or job.org_id != actor.org_id:
            raise NotFoundError("Import job not found", code=ERROR_NOT_FOUND)
        ensure_project_visible(actor, job.project_id)
        return job


def _parse_plan(payload: bytes) -> dict[str, Any]:
    try:
        document = json.loads(payload)
    except (ValueError, UnicodeDecodeError) as exc:
        raise InvalidPlanError(f"The upload is not JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise InvalidPlanError("A Terraform plan is a JSON object")
    if "format_version" not in document:
        raise InvalidPlanError("Missing format_version: this is not `terraform show -json` output")
    changes = document.get("resource_changes")
    if not isinstance(changes, list) or not changes:
        raise InvalidPlanError("Missing resource_changes: the plan has nothing to import")
    return document


def _cursor_key(cursor: str | None, prefix: IdPrefix) -> CursorKey | None:
    if not cursor:
        return None
    try:
        at, public_id = decode_cursor(cursor)
        return at, decode(public_id, prefix)
    except ValueError as exc:
        raise OctopodaError("Malformed cursor", code=ERROR_CURSOR, status_code=422, paths=["cursor"]) from exc


__all__ = ["CreatedImport", "ImportService"]


@dataclass(frozen=True, slots=True)
class CreatedExport:
    job: ExportJob
    replayed: bool


class ExportService:
    """Start, read and download a deterministic HCL export. Rendering happens in the runner."""

    def __init__(
        self,
        session: AsyncSession,
        jobs: ExportJobRepository,
        *,
        snapshots: VersionSnapshots,
        artifacts: ArtifactStore,
        settings: Settings,
        runner: ExportRunner,
        download_ttl_seconds: int = 600,
        audit: AuditTrail | None = None,
        sync: SyncReporter | None = None,
    ) -> None:
        self._audit = audit or NullAuditTrail()
        self._sync = sync or NullSyncReporter()
        self._session = session
        self._jobs = jobs
        self._snapshots = snapshots
        self._artifacts = artifacts
        self._settings = settings
        self._runner = runner
        self._download_ttl = download_ttl_seconds

    async def start(
        self,
        actor: ActorContext,
        *,
        architecture_id: UUID,
        version_id: UUID,
        target: str,
        idempotency_key: str,
        project_id: UUID | None = None,
    ) -> CreatedExport:
        require_read(actor)
        if not idempotency_key or len(idempotency_key) > MAX_IDEMPOTENCY_KEY:
            raise InvalidPlanError("An Idempotency-Key header (1..255 chars) is required")
        try:
            export_target = ExportTarget(target)
        except ValueError as exc:
            raise InvalidTargetError(f"Unsupported export target {target!r}") from exc
        if export_target not in {ExportTarget.TERRAFORM, ExportTarget.OPENTOFU}:
            raise InvalidTargetError(f"Unsupported export target {target!r}")
        scope = f"POST /v1/architectures/{architecture_id}/versions/{version_id}/exports"
        request_hash = hashlib.sha256(f"{version_id}:{export_target.value}".encode()).hexdigest()
        replay = await self._replay(actor, scope, idempotency_key, request_hash)
        if replay is not None:
            return replay
        snapshot = await self._snapshots.snapshot(actor.org_id, architecture_id, version_id)
        if snapshot is None:
            raise NotFoundError("Version not found", code=ERROR_NOT_FOUND)
        job = ExportJob(
            org_id=actor.org_id,
            architecture_id=architecture_id,
            version_id=version_id,
            target=export_target,
            status=JobStatus.QUEUED,
            diagnostics=[],
            requested_by=actor.actor,
        )
        await self._jobs.insert(job)
        await keys.store_response(
            self._session,
            org_id=actor.org_id,
            scope=scope,
            key=idempotency_key,
            request_hash=request_hash,
            response={"exportId": encode(IdPrefix.EXPORT, job.id)},
        )
        await self._audit.record(
            AuditEntry(
                org_id=actor.org_id,
                actor=actor.actor,
                action=AuditAction.EXPORT_STARTED,
                subject_type="export",
                subject_id=encode(IdPrefix.EXPORT, job.id),
                project_id=project_id,
                architecture_id=architecture_id,
                detail={"versionId": encode(IdPrefix.VERSION, version_id), "target": export_target.value},
            )
        )
        if project_id is not None:
            await self._sync.start(
                SyncStart(
                    org_id=actor.org_id,
                    project_id=project_id,
                    component=SyncComponent.TERRAFORM_EXPORT,
                    trigger="manual.export",
                    architecture_id=architecture_id,
                    idempotency_key=export_attempt_key(job.id),
                )
            )
        return CreatedExport(job=job, replayed=False)

    async def _replay(
        self, actor: ActorContext, scope: str, idempotency_key: str, request_hash: str
    ) -> CreatedExport | None:
        stored = await keys.get_response(self._session, org_id=actor.org_id, scope=scope, key=idempotency_key)
        if stored is None:
            return None
        if stored.request_hash != request_hash:
            raise ConflictError(
                "This Idempotency-Key was used for a different export", code=ERROR_IDEMPOTENCY
            )
        export_id = (stored.response or {}).get("exportId")
        job = await self._jobs.get(decode(str(export_id), IdPrefix.EXPORT)) if export_id else None
        if job is None:
            return None
        return CreatedExport(job=job, replayed=True)

    async def enqueue(self, created: CreatedExport) -> None:
        if created.replayed or created.job.status != JobStatus.QUEUED:
            return
        client = get_temporal_client() if self._settings.terraform_temporal_enabled else None
        if client is not None:
            await client.start_workflow(
                "ExportModuleWorkflow",
                str(created.job.id),
                id=f"export-{created.job.id}",
                task_queue=self._settings.temporal_task_queue,
            )
            return
        start_export_in_process(self._runner, created.job.id)

    async def get(self, actor: ActorContext, job_id: UUID) -> ExportJobView:
        require_read(actor)
        job = await self._load(actor, job_id)
        return await self._view(job)

    async def list_exports(
        self,
        actor: ActorContext,
        *,
        project_id: UUID,
        architecture_id: UUID,
        cursor: str | None,
        limit: int,
    ) -> ExportJobPage:
        """The architecture's exports, newest first, each with a download URL when it is ready."""
        require_read(actor)
        ensure_project_visible(actor, project_id)
        page_size = clamp_limit(limit)
        rows = await self._jobs.find(
            actor.org_id,
            architecture_id,
            after=_cursor_key(cursor, IdPrefix.EXPORT),
            limit=page_size + 1,
        )
        page, has_more = rows[:page_size], len(rows) > page_size
        views = [await self._view(job) for job in page]
        next_cursor = (
            encode_cursor(page[-1].created_at, encode(IdPrefix.EXPORT, page[-1].id))
            if has_more and page
            else None
        )
        return ExportJobPage(data=views, next_cursor=next_cursor)

    async def _view(self, job: ExportJob) -> ExportJobView:
        download_url = None
        if job.bundle_uri is not None and self._artifacts.remote:
            download_url = await self._artifacts.signed_url(
                ArtifactRef(
                    uri=job.bundle_uri,
                    key=f"exports/{job.id}/module.zip",
                    size_bytes=0,
                    sha256=job.bundle_hash or "",
                ),
                ttl_seconds=self._download_ttl,
            )
        return ExportJobView(
            id=job.id,
            architecture_id=job.architecture_id,
            version_id=job.version_id,
            target=job.target.value,
            status=job.status.value,
            bundle_hash=job.bundle_hash,
            diagnostics=job.diagnostics,
            download_url=download_url,
            created_at=job.created_at,
            finished_at=job.finished_at,
        )

    async def artifact(self, actor: ActorContext, job_id: UUID) -> bytes:
        require_read(actor)
        job = await self._load(actor, job_id)
        if job.status != JobStatus.SUCCEEDED or job.bundle_uri is None:
            raise ConflictError("The export artifact is not ready", code=ERROR_ARTIFACT)
        bundle = await self._artifacts.read(job.bundle_uri)
        if bundle is None:
            raise ConflictError("The export artifact is missing", code=ERROR_ARTIFACT)
        return bundle

    async def _load(self, actor: ActorContext, job_id: UUID) -> ExportJob:
        job = await self._jobs.get(job_id)
        if job is None or job.org_id != actor.org_id:
            raise NotFoundError("Export job not found", code=ERROR_NOT_FOUND)
        return job


__all__ = ["CreatedExport", "CreatedImport", "ExportService", "ImportService"]

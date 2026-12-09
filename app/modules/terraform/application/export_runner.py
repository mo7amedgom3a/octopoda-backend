"""The export job body: render → validate → zip → store, then report.

Same shape as the import runner: one callable used by the Temporal activity and by the in-process
task, one commit per step, and failures recorded on the job instead of raised.
"""

import asyncio
import hashlib
import tempfile
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import asdict
from pathlib import Path
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.db.session import session_scope
from app.core.ids import IdPrefix, encode
from app.modules.terraform.application.archive import build_zip
from app.modules.terraform.application.exporter import TerraformExporter
from app.modules.terraform.application.validation import validate_module
from app.modules.terraform.domain.entities import ExportJob
from app.modules.terraform.domain.repositories import ExportJobRepository, TerraformPlanRepository
from app.modules.terraform.domain.value_objects import JobStatus
from app.modules.terraform.ports.inbound import HclDiagnosticDTO
from app.modules.terraform.ports.outbound import ArtifactStore, CatalogKinds, VersionSnapshots
from app.shared.clock import utcnow
from app.shared.sync import NullSyncReporter, SyncComponent, SyncFinish, SyncOutcome, SyncReporter

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
SnapshotsFactory = Callable[[AsyncSession], VersionSnapshots]
KindsFactory = Callable[[AsyncSession], CatalogKinds]
JobsFactory = Callable[[AsyncSession], ExportJobRepository]
PlansFactory = Callable[[AsyncSession], TerraformPlanRepository]

VALIDATED = "OCTO_TF_200_VALIDATED"
SHAPED_BY_PLAN = "OCTO_TF_200_PLAN"
RENDER_FAILED = "OCTO_TF_500_RENDER"


class ExportRunner:
    def __init__(
        self,
        *,
        snapshots: SnapshotsFactory,
        kinds: KindsFactory,
        jobs: JobsFactory,
        artifacts: ArtifactStore,
        settings: Settings,
        sessions: SessionFactory = session_scope,
        sync: Callable[[AsyncSession], SyncReporter] | None = None,
        plans: PlansFactory | None = None,
    ) -> None:
        self._sync = sync or (lambda _session: NullSyncReporter())
        self._plans = plans
        self._snapshots = snapshots
        self._kinds = kinds
        self._jobs = jobs
        self._artifacts = artifacts
        self._settings = settings
        self._sessions = sessions

    async def run(self, job_id: UUID) -> None:
        try:
            async with self._sessions() as session:
                await self._execute(session, job_id)
        except Exception as exc:  # noqa: BLE001 - the job row is the failure surface
            await self._fail(job_id, f"{exc.__class__.__name__}: {exc}")

    async def _execute(self, session: AsyncSession, job_id: UUID) -> None:
        jobs = self._jobs(session)
        job = await jobs.get(job_id)
        if job is None or job.status in {JobStatus.SUCCEEDED, JobStatus.CANCELLED}:
            return
        job.status = JobStatus.RUNNING
        await jobs.update(job)
        await session.commit()

        # The approved generation plan shapes every export (variables, tags, backend, tests).
        plan = await self._plans(session).approved(job.org_id, job.architecture_id) if self._plans else None
        exporter = TerraformExporter(self._snapshots(session), self._kinds(session))
        module = await exporter.render(
            job.org_id,
            job.architecture_id,
            job.version_id,
            target=job.target.value,
            spec=plan.spec if plan is not None else None,
        )
        if module is None:
            await self._failed(jobs, session, job, RENDER_FAILED, "unsupported export target")
            return

        diagnostics = [diagnostic for diagnostic in module.diagnostics]
        if plan is not None:
            diagnostics.append(
                HclDiagnosticDTO(
                    level="info",
                    code=SHAPED_BY_PLAN,
                    message=f"shaped by generation plan {encode(IdPrefix.TERRAFORM_PLAN, plan.id)}",
                )
            )
        with tempfile.TemporaryDirectory(prefix="octopoda-export-") as directory:
            validation = await validate_module(
                module.files,
                workdir=Path(directory),
                plugin_dir=self._settings.terraform_plugin_dir,
            )
        diagnostics.extend(validation.diagnostics)
        if not validation.ok:
            await self._failed(
                jobs,
                session,
                job,
                diagnostics[0].code if diagnostics else RENDER_FAILED,
                "the generated module did not validate",
                diagnostics=diagnostics,
            )
            return
        diagnostics.append(
            HclDiagnosticDTO(
                level="info",
                code=VALIDATED,
                message=f"terraform validation: {validation.validated}",
            )
        )

        bundle = build_zip(module.files)
        reference = await self._artifacts.put(f"exports/{job.id}/module.zip", bundle)
        job.bundle_uri = reference.uri
        job.bundle_hash = _zip_hash(bundle)
        job.diagnostics = [_diagnostic(item) for item in diagnostics]
        job.status = JobStatus.SUCCEEDED
        job.finished_at = utcnow()
        await jobs.update(job)
        await jobs.write_event(
            job,
            "export.completed",
            {
                "exportId": encode(IdPrefix.EXPORT, job.id),
                "versionId": encode(IdPrefix.VERSION, job.version_id),
                "bundleHash": job.bundle_hash,
                "components": module.components,
                "validated": validation.validated,
            },
        )
        warnings = tuple(item.message for item in diagnostics if item.level == "warning")[:20]
        await self._sync(session).finish_by_key(
            job.org_id,
            SyncComponent.TERRAFORM_EXPORT,
            f"export-{job.id}",
            SyncFinish(outcome=SyncOutcome.SUCCEEDED, warnings=warnings),
        )
        await session.commit()

    async def _fail(self, job_id: UUID, message: str) -> None:
        async with self._sessions() as session:
            jobs = self._jobs(session)
            job = await jobs.get(job_id)
            if job is None:
                return
            await self._failed(jobs, session, job, RENDER_FAILED, message)

    async def _failed(
        self,
        jobs: ExportJobRepository,
        session: AsyncSession,
        job: ExportJob,
        code: str,
        message: str,
        *,
        diagnostics: Sequence[HclDiagnosticDTO] = (),
    ) -> None:
        job.status = JobStatus.FAILED
        job.diagnostics = [_diagnostic(item) for item in diagnostics] or [
            {"level": "error", "code": code, "message": message[:2000]}
        ]
        job.finished_at = utcnow()
        await jobs.update(job)
        await jobs.write_event(
            job, "export.failed", {"exportId": encode(IdPrefix.EXPORT, job.id), "code": code}
        )
        await self._sync(session).finish_by_key(
            job.org_id,
            SyncComponent.TERRAFORM_EXPORT,
            f"export-{job.id}",
            SyncFinish(outcome=SyncOutcome.FAILED, error={"code": code, "message": message[:500]}),
        )
        await session.commit()


def start_export_in_process(runner: ExportRunner, job_id: UUID) -> None:
    task = asyncio.create_task(runner.run(job_id), name=f"export-{job_id}")
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


_TASKS: set[asyncio.Task[None]] = set()


def _zip_hash(bundle: bytes) -> str:
    return hashlib.sha256(bundle).hexdigest()


def _diagnostic(item: HclDiagnosticDTO) -> dict[str, object]:
    data = asdict(item)
    return {key: value for key, value in data.items() if value is not None}


__all__ = ["ExportRunner", "start_export_in_process"]

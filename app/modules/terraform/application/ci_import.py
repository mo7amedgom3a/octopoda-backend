"""Import a CI/repository ``plan.json`` synchronously (``PlanImportPort``).

The upload route returns 202 and runs the job in the background; a repository sync is *already* a
background job, so it creates the same ``import_jobs`` row (source ``ci``, commit, branch, root)
and runs the same ``ImportRunner`` inline. Sanitizer, mapper, quarantine, proposal, Sync Health and
audit are therefore identical to an upload. The job key makes a retried sync reuse its import.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.session import session_scope
from app.modules.terraform.application.reconcile import ExportBaseline
from app.modules.terraform.application.runner import ImportRunner, ReconcileOptions
from app.modules.terraform.domain.entities import ImportJob
from app.modules.terraform.domain.repositories import ImportJobRepository
from app.modules.terraform.domain.value_objects import (
    Coverage,
    IacFormat,
    ImportSource,
    JobStatus,
    SourceFile,
)
from app.modules.terraform.ports.inbound import PlanImportRequest, PlanImportResult
from app.modules.terraform.ports.outbound import WarehouseProposals

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
JobsFactory = Callable[[AsyncSession], ImportJobRepository]
WarehouseFactory = Callable[[AsyncSession], WarehouseProposals]


class CiPlanImporter:
    def __init__(
        self,
        *,
        runner: ImportRunner,
        jobs: JobsFactory,
        warehouse: WarehouseFactory,
        sessions: SessionFactory = session_scope,
    ) -> None:
        self._runner = runner
        self._jobs = jobs
        self._warehouse = warehouse
        self._sessions = sessions

    async def import_plan(self, request: PlanImportRequest) -> PlanImportResult:
        raw = json.dumps(request.document, sort_keys=True).encode("utf-8")
        async with self._sessions() as session:
            jobs = self._jobs(session)
            job = await jobs.get_by_key(request.org_id, request.idempotency_key)
            if job is None:
                job = ImportJob(
                    org_id=request.org_id,
                    project_id=request.project_id,
                    architecture_id=request.architecture_id,
                    source=ImportSource.CI,
                    format=IacFormat.TERRAFORM,
                    commit_sha=request.commit_sha,
                    branch=request.branch,
                    root_path=request.root_path,
                    files_manifest=[
                        SourceFile(
                            path="plan.json", sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw)
                        )
                    ],
                    status=JobStatus.QUEUED,
                    coverage=Coverage(),
                    unmapped=[],
                    idempotency_key=request.idempotency_key,
                    requested_by=request.requested_by,
                )
                inserted = await jobs.insert(job)
                job = inserted or await jobs.get_by_key(request.org_id, request.idempotency_key) or job
                await session.commit()
        summary: dict[str, Any] | None = None
        if job.status not in {JobStatus.SUCCEEDED, JobStatus.QUARANTINED, JobStatus.FAILED}:
            options = (
                ReconcileOptions(
                    root=request.root_path or ".", baseline=ExportBaseline.from_dict(request.baseline)
                )
                if request.reconcile
                else None
            )
            summary = await self._runner.run(job.id, document=request.document, reconcile=options)
        async with self._sessions() as session:
            finished = await self._jobs(session).get(job.id)
            assert finished is not None  # noqa: S101 - created above
            proposal_id = None
            if finished.change_set_id is not None:
                reference = await self._warehouse(session).proposal_for_change_set(
                    finished.org_id, finished.change_set_id
                )
                proposal_id = reference.proposal_id if reference is not None else None
        return PlanImportResult(
            import_id=finished.id,
            status=finished.status.value,
            coverage=finished.coverage.model_dump(),
            unmapped=tuple(entry.type for entry in finished.unmapped),
            change_set_id=finished.change_set_id,
            proposal_id=proposal_id,
            error=finished.error,
            in_sync=request.reconcile
            and finished.status is JobStatus.SUCCEEDED
            and finished.change_set_id is None,
            reconcile=summary,
        )


__all__ = ["CiPlanImporter"]

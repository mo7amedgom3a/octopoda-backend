"""The import job body: one callable used by the Temporal activity and by the in-process task.

Why one function and two callers: the API starts a durable workflow when a Temporal client is
attached, and otherwise runs the very same steps in a background task. The activity and the task
therefore cannot drift.

Each step is committed before the next one starts (the job is a record on its own, not a request),
and every step writes a ``job.progress`` outbox row so the UI sees progress over the socket.
"""

import asyncio
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.session import session_scope
from app.core.ids import IdPrefix, encode
from app.modules.terraform.application.dto import ImportPlan, SanitizedPlan
from app.modules.terraform.application.importer import build_import
from app.modules.terraform.application.reconcile import (
    ExportBaseline,
    ReconcilePlan,
    head_from_snapshot,
    reconcile,
)
from app.modules.terraform.application.sanitizer import sanitize_plan
from app.modules.terraform.domain.entities import ImportJob
from app.modules.terraform.domain.repositories import ImportJobRepository
from app.modules.terraform.domain.value_objects import JobStatus
from app.modules.terraform.ports.outbound import (
    ArtifactStore,
    CatalogKinds,
    KindRule,
    ProposalRefDTO,
    WarehouseProposals,
)
from app.shared.audit import AuditAction, AuditEntry, AuditOutcome, AuditTrail, NullAuditTrail
from app.shared.authz import ActorContext, Scope
from app.shared.clock import utcnow
from app.shared.sync import NullSyncReporter, SyncComponent, SyncFinish, SyncOutcome, SyncReporter, SyncStart

#: Step → percent, mirrored by the UI and the plan (P4-11).
PROGRESS = {"sanitize": 20, "map": 60, "propose": 90, "done": 100}

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
JobsFactory = Callable[[AsyncSession], ImportJobRepository]
KindsFactory = Callable[[AsyncSession], CatalogKinds]
WarehouseFactory = Callable[[AsyncSession], WarehouseProposals]
SyncFactory = Callable[[AsyncSession], SyncReporter]
AuditFactory = Callable[[AsyncSession], AuditTrail]

#: Keep strong references so an in-process task is never garbage-collected mid-run.
_TASKS: set[asyncio.Task[Any]] = set()


@dataclass(frozen=True, slots=True)
class ReconcileOptions:
    """Reconcile against the head instead of adding everything (two-way git sync)."""

    root: str = "."
    baseline: ExportBaseline | None = None  # what the platform last pushed to this root


class ImportJobError(Exception):
    """A job failure with a stable code (stored on the job, never raised to a client)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ImportRunner:
    def __init__(
        self,
        *,
        kinds: KindsFactory,
        warehouse: WarehouseFactory,
        jobs: JobsFactory,
        artifacts: ArtifactStore,
        sessions: SessionFactory = session_scope,
        sync: SyncFactory | None = None,
        audit: AuditFactory | None = None,
    ) -> None:
        self._sync = sync or (lambda _session: NullSyncReporter())
        self._audit = audit or (lambda _session: NullAuditTrail())
        self._jobs = jobs
        self._kinds = kinds
        self._warehouse = warehouse
        self._artifacts = artifacts
        self._sessions = sessions

    async def run(
        self,
        job_id: UUID,
        *,
        document: dict[str, Any] | None = None,
        reconcile: ReconcileOptions | None = None,
    ) -> dict[str, Any] | None:
        """Run one job to a terminal state; failures are recorded, never raised to the caller.

        Returns the reconcile summary (``ReconcilePlan.summary()``) when ``reconcile`` was asked."""
        try:
            async with self._sessions() as session:
                return await self._execute(session, job_id, document, reconcile)
        except Exception as exc:  # noqa: BLE001 - a failed job must stay visible, not vanish
            await self._record_failure(job_id, exc)
            return None

    # --- steps ---------------------------------------------------------------------------------

    async def _execute(
        self,
        session: AsyncSession,
        job_id: UUID,
        document: dict[str, Any] | None,
        options: ReconcileOptions | None = None,
    ) -> dict[str, Any] | None:
        jobs = self._jobs(session)
        job = await jobs.get(job_id)
        if job is None or job.status in {JobStatus.SUCCEEDED, JobStatus.QUARANTINED}:
            return None

        plan = document
        if plan is None and job.plan_uri is not None:
            plan = await self._artifacts.read_json(job.plan_uri)
        if plan is None:
            raise ImportJobError("OCTO_TF_422_PLAN", "the uploaded plan is no longer available")

        sanitized = sanitize_plan(plan)
        if sanitized.leak is not None:
            await self._quarantine(jobs, session, job, sanitized.leak)
            return None

        job.status = JobStatus.RUNNING
        job.started_at = utcnow()
        job.redaction_count = sanitized.count
        await jobs.update(job)
        await jobs.write_progress(job, step="sanitize", percent=PROGRESS["sanitize"])
        await self._sync(session).start(_sync_start(job))
        await session.commit()

        result, rules = await self._map(session, jobs, job, sanitized)
        reconciled: ReconcilePlan | None = None
        if options is not None:
            reconciled = await self._reconcile(session, job, result, rules, options)
            result = replace(result, ops=reconciled.ops)
        await jobs.write_progress(job, step="propose", percent=PROGRESS["propose"])
        await session.commit()

        reference = (
            None
            if reconciled is not None and reconciled.in_sync
            else await self._propose(session, job, result, reconciled)
        )
        job.coverage = result.coverage
        job.unmapped = result.unmapped
        job.redaction_count = sanitized.count
        job.change_set_id = reference.change_set_id if reference is not None else None
        job.status = JobStatus.SUCCEEDED
        job.finished_at = utcnow()
        await jobs.update(job)
        await jobs.write_progress(job, step="done", percent=PROGRESS["done"])
        await jobs.write_event(
            job,
            "import.completed",
            {
                "jobId": _public(job.id),
                "changeSetId": _public_change_set(job.change_set_id),
                "proposalId": _public_proposal(reference),
                "coverage": result.coverage.model_dump(),
                "inSync": reconciled.in_sync if reconciled is not None else None,
            },
        )
        warnings = tuple(f"{entry.type} imported as generic" for entry in result.unmapped)
        await self._finish(
            session,
            job,
            SyncFinish(
                outcome=SyncOutcome.SUCCEEDED,
                warnings=warnings,
                coverage=result.coverage.model_dump(),
                change_set_id=job.change_set_id,
            ),
        )
        await session.commit()
        return reconciled.summary() if reconciled is not None else None

    async def _reconcile(
        self,
        session: AsyncSession,
        job: ImportJob,
        result: ImportPlan,
        rules: Mapping[str, KindRule | None],
        options: ReconcileOptions,
    ) -> ReconcilePlan:
        snapshot = await self._warehouse(session).head_snapshot(job.org_id, job.architecture_id)
        if snapshot is None:
            raise ImportJobError("OCTO_TF_404_NOT_FOUND", "the architecture no longer exists")
        components, edges = head_from_snapshot(snapshot)
        return reconcile(result, components, edges, rules, root=options.root, baseline=options.baseline)

    async def _map(
        self,
        session: AsyncSession,
        jobs: ImportJobRepository,
        job: ImportJob,
        sanitized: SanitizedPlan,
    ) -> tuple[ImportPlan, Mapping[str, KindRule | None]]:
        changes = sanitized.document.get("resource_changes")
        types = {
            str(change.get("type"))
            for change in changes or []
            if isinstance(change, dict) and change.get("type")
        }
        rules = await self._kinds(session).many(types)
        result = build_import(sanitized.document, rules, redacted=sanitized.redacted)
        await jobs.write_progress(job, step="map", percent=PROGRESS["map"])
        return result, rules

    async def _propose(
        self, session: AsyncSession, job: ImportJob, result: ImportPlan, plan: ReconcilePlan | None = None
    ) -> ProposalRefDTO:
        warehouse = self._warehouse(session)
        base_revision = await warehouse.head_revision(job.org_id, job.architecture_id)
        if base_revision is None:
            raise ImportJobError("OCTO_TF_404_NOT_FOUND", "the architecture no longer exists")
        if not result.ops:
            raise ImportJobError("OCTO_TF_422_PLAN", "the plan contains no importable resources")
        reference = await warehouse.propose(
            _actor(job),
            job.org_id,
            job.architecture_id,
            base_revision=base_revision,
            title=_title(job, result, plan),
            rationale=_rationale(result, plan),
            ops=result.ops,
        )
        if reference is None:
            raise ImportJobError("OCTO_TF_404_NOT_FOUND", "the architecture no longer exists")
        return reference

    # --- terminal states -----------------------------------------------------------------------

    async def _quarantine(
        self,
        jobs: ImportJobRepository,
        session: AsyncSession,
        job: ImportJob,
        leak: str,
    ) -> None:
        job.status = JobStatus.QUARANTINED
        job.error = {"code": "OCTO_TF_422_QUARANTINED", "message": f"credential pattern survived: {leak}"}
        job.finished_at = utcnow()
        await jobs.update(job)
        await jobs.write_event(
            job, "import.failed", {"jobId": _public(job.id), "code": "OCTO_TF_422_QUARANTINED"}
        )
        await self._finish(session, job, SyncFinish(outcome=SyncOutcome.FAILED, error=job.error))
        await session.commit()

    async def _record_failure(self, job_id: UUID, exc: Exception) -> None:
        code = exc.code if isinstance(exc, ImportJobError) else "OCTO_TF_500_IMPORT"
        message = str(exc) or exc.__class__.__name__
        async with self._sessions() as session:
            jobs = self._jobs(session)
            job = await jobs.get(job_id)
            if job is None:
                return
            job.status = JobStatus.FAILED
            job.error = {"code": code, "message": message[:2000]}
            job.finished_at = utcnow()
            await jobs.update(job)
            await jobs.write_event(job, "import.failed", {"jobId": _public(job.id), "code": code})
            await self._finish(session, job, SyncFinish(outcome=SyncOutcome.FAILED, error=job.error))
            await session.commit()

    async def _finish(self, session: AsyncSession, job: ImportJob, result: SyncFinish) -> None:
        """Close the job's Sync Health attempt (opened when the job started) and audit the outcome."""
        sync = self._sync(session)
        start = _sync_start(job)
        await sync.start(start)  # idempotent by key: opens the attempt only if the job never ran
        await sync.finish_by_key(job.org_id, start.component, f"import-{job.id}", result)
        succeeded = result.outcome is SyncOutcome.SUCCEEDED
        await self._audit(session).record(
            AuditEntry(
                org_id=job.org_id,
                actor=job.requested_by,
                action=AuditAction.IMPORT_FINISHED,
                subject_type="import",
                subject_id=_public(job.id),
                outcome=AuditOutcome.SUCCESS if succeeded else AuditOutcome.FAILURE,
                project_id=job.project_id,
                architecture_id=job.architecture_id,
                detail={
                    "status": job.status.value,
                    "coverage": job.coverage.model_dump() if succeeded else None,
                    "changeSetId": _public_change_set(job.change_set_id),
                    "error": job.error,
                },
            )
        )


def start_in_process(runner: ImportRunner, job_id: UUID, *, document: dict[str, Any]) -> None:
    """Schedule the in-process fallback and keep a reference until it finishes."""
    task = asyncio.create_task(runner.run(job_id, document=document), name=f"import-{job_id}")
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def _title(job: ImportJob, result: ImportPlan, plan: ReconcilePlan | None) -> str:
    if plan is None:
        return f"Import {len(result.components)} components from Terraform"
    where = f" @ {job.commit_sha[:7]}" if job.commit_sha else ""
    return f"Sync from Terraform{where}: +{len(plan.added)} ~{len(plan.updated)} -{len(plan.removed)}"


def _rationale(result: ImportPlan, plan: ReconcilePlan | None) -> str:
    coverage = (
        f"{result.coverage.supported} supported, {result.coverage.generic} generic, "
        f"{result.coverage.total} resources"
    )
    if plan is None:
        return coverage
    return (
        f"Reconciled the repository with the head: {len(plan.matched)} matched, {len(plan.added)} added, "
        f"{len(plan.updated)} updated, {len(plan.removed)} removed, {plan.edges_added} connections added, "
        f"{plan.edges_removed} removed. {coverage}"
    )


def _actor(job: ImportJob) -> ActorContext:
    """The requester, with the propose capability the job needs (no role, token-style scopes)."""
    return ActorContext(
        actor=job.requested_by,
        org_id=job.org_id,
        org_slug="",
        role=None,
        scopes=frozenset({Scope.ARCH_PROPOSE.value, Scope.ARCH_READ.value}),
        project_ids=None,
        token_id=None,
    )


def _sync_start(job: ImportJob) -> SyncStart:
    return SyncStart(
        org_id=job.org_id,
        project_id=job.project_id,
        component=SyncComponent.TERRAFORM_IMPORT,
        trigger="ci.plan.upload" if job.source.value == "ci" else "manual.upload",
        architecture_id=job.architecture_id,
        idempotency_key=f"import-{job.id}",
    )


def _public(job_id: UUID) -> str:
    return encode(IdPrefix.IMPORT, job_id)


def _public_change_set(change_set_id: UUID | None) -> str | None:
    return None if change_set_id is None else encode(IdPrefix.CHANGE_SET, change_set_id)


def _public_proposal(reference: object) -> str | None:
    proposal_id = getattr(reference, "proposal_id", None)
    return None if proposal_id is None else encode(IdPrefix.PROPOSAL, proposal_id)


__all__ = ["PROGRESS", "ImportJobError", "ImportRunner", "ReconcileOptions", "start_in_process"]

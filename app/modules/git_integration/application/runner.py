"""The repository-sync job body (in-process task today; a Temporal activity later).

fetch → one sandbox pass (scanners + credential-free plan) → import proposal → diff + cost →
report. Every step's result lands in ``ci_syncs.report`` even when a later step fails, so a failed
sync still shows what it learned (P6).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.session import session_scope
from app.core.ids import IdPrefix, encode
from app.modules.git_integration.domain.entities import CiSync, Repository
from app.modules.git_integration.domain.report import component_diff, verdict
from app.modules.git_integration.domain.repositories import GitStore
from app.modules.git_integration.domain.value_objects import Verdict
from app.modules.git_integration.ports.outbound import (
    CostReader,
    GraphReader,
    PlanImporter,
    RepoScanner,
    RepoSource,
)
from app.shared.audit import AuditAction, AuditEntry, AuditOutcome, AuditTrail
from app.shared.clock import utcnow
from app.shared.sync import SyncComponent, SyncFinish, SyncOutcome, SyncReporter
from app.shared.vocabulary import ActorRef

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
TERMINAL = {"succeeded", "failed"}
_TASKS: set[asyncio.Task[None]] = set()


def sync_attempt_key(sync_id: UUID) -> str:
    return f"git-{sync_id}"


class SyncStepError(Exception):
    def __init__(self, step: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.step = step
        self.message = message
        self.detail = detail or {}


class RepoSyncRunner:
    def __init__(
        self,
        *,
        source: RepoSource,
        scanner: RepoScanner,
        importer: PlanImporter,
        store: Callable[[AsyncSession], GitStore],
        graphs: Callable[[AsyncSession], GraphReader],
        costs: Callable[[AsyncSession], CostReader],
        sync: Callable[[AsyncSession], SyncReporter],
        audit: Callable[[AsyncSession], AuditTrail],
        sessions: SessionFactory = session_scope,
    ) -> None:
        self._source = source
        self._scanner = scanner
        self._importer = importer
        self._store = store
        self._graphs = graphs
        self._costs = costs
        self._sync = sync
        self._audit = audit
        self._sessions = sessions

    async def run(self, sync_id: UUID) -> None:
        async with self._sessions() as session:
            store = self._store(session)
            ci_sync = await store.get_sync(sync_id)
            if ci_sync is None or (ci_sync.report or {}).get("status") in TERMINAL:
                return
            repository = await store.get_repository(ci_sync.org_id, ci_sync.repository_id)
            if repository is None or repository.architecture_id is None:
                return
            report: dict[str, Any] = dict(ci_sync.report or {})
            report.update(status="running", startedAt=utcnow().isoformat())
            ci_sync.report = report
            await store.update_sync(ci_sync)
            await session.commit()
        try:
            await self._execute(ci_sync, repository, report)
            report["status"] = "succeeded"
        except SyncStepError as exc:
            report["status"] = "failed"
            report["error"] = {"step": exc.step, "message": exc.message[:2000], **exc.detail}
        except Exception as exc:  # noqa: BLE001 - a failed sync must stay visible, not vanish
            report["status"] = "failed"
            report["error"] = {
                "step": report.get("step", "sync"),
                "message": f"{exc.__class__.__name__}: {exc}"[:2000],
            }
        await self._finish(ci_sync, repository, report)

    async def _execute(self, ci_sync: CiSync, repository: Repository, report: dict[str, Any]) -> None:
        assert repository.architecture_id is not None  # noqa: S101 - checked in run()
        actor = ActorRef.model_validate(report["requestedBy"])
        report["step"] = "fetch"
        try:
            snapshot = await self._source.fetch(
                repository.full_name,
                branch=ci_sync.branch or repository.default_branch,
                root_path=repository.root_path,
            )
        except LookupError as exc:
            raise SyncStepError("fetch", f"repository {repository.full_name!r} not found") from exc
        ci_sync.commit_sha = snapshot.commit_sha
        report["repository"] = {
            "fullName": snapshot.full_name,
            "branch": snapshot.branch,
            "commitSha": snapshot.commit_sha,
            "rootPath": snapshot.root_path,
            "files": len(snapshot.files),
            "skipped": list(snapshot.skipped)[:50],
        }
        if not snapshot.files:
            raise SyncStepError("fetch", "the repository has no Terraform files under the root path")

        async with self._sessions() as session:
            head = await self._graphs(session).head(ci_sync.org_id, repository.architecture_id)
        addresses = {address: node.id for node in head for address in node.addresses}

        report["step"] = "scan"
        try:
            scan = await self._scanner.scan(
                org_id=ci_sync.org_id,
                project_id=repository.project_id,
                architecture_id=repository.architecture_id,
                actor=actor,
                files=snapshot.files,
                source_addresses=addresses,
            )
        except ValueError as exc:  # SourceScanError: unsafe or oversized input
            raise SyncStepError("scan", str(exc)) from exc
        report["findings"] = {
            "runId": encode(IdPrefix.RUN, scan.run_id),
            "status": scan.status,
            "summary": scan.summary,
            "top": list(scan.top_findings),
        }
        report["plan"] = {"summary": scan.plan_summary, "error": scan.plan_error}
        if scan.plan is None:
            message = (scan.plan_error or {}).get("message") or "terraform plan failed"
            raise SyncStepError("plan", message, {"planStep": (scan.plan_error or {}).get("step")})

        report["step"] = "import"
        imported = await self._importer.import_plan(
            org_id=ci_sync.org_id,
            project_id=repository.project_id,
            architecture_id=repository.architecture_id,
            actor=actor,
            document=scan.plan,
            idempotency_key=f"git-sync-{ci_sync.id}",
            commit_sha=snapshot.commit_sha,
            branch=snapshot.branch,
            root_path=snapshot.root_path,
        )
        ci_sync.import_job_id = imported.import_id
        report["import"] = {
            "importId": encode(IdPrefix.IMPORT, imported.import_id),
            "status": imported.status,
            "coverage": imported.coverage,
            "unmapped": list(imported.unmapped),
            "changeSetId": encode(IdPrefix.CHANGE_SET, imported.change_set_id)
            if imported.change_set_id
            else None,
            "proposalId": encode(IdPrefix.PROPOSAL, imported.proposal_id) if imported.proposal_id else None,
        }
        if imported.status != "succeeded":
            raise SyncStepError(
                "import", (imported.error or {}).get("message") or f"import {imported.status}"
            )

        report["step"] = "impact"
        if imported.proposal_id is not None:
            await self._impact(ci_sync, imported.proposal_id, head, report)
        report.pop("step", None)

    async def _impact(
        self, ci_sync: CiSync, proposal_id: UUID, head: list[Any], report: dict[str, Any]
    ) -> None:
        """Diff and cost are informative: a failure is a note on the report, not a failed sync."""
        async with self._sessions() as session:
            try:
                proposed = await self._graphs(session).proposal(ci_sync.org_id, proposal_id)
                if proposed is not None:
                    report["diff"] = component_diff(head, proposed)
            except Exception as exc:  # noqa: BLE001 - informative only
                report.setdefault("notes", []).append(f"diff unavailable: {exc}"[:300])
            try:
                cost = await self._costs(session).cost_delta(ci_sync.org_id, proposal_id)
            except Exception as exc:  # noqa: BLE001 - e.g. no rate card for the region
                report.setdefault("notes", []).append(
                    f"cost unavailable: {exc.__class__.__name__}: {exc}"[:300]
                )
                cost = None
        if cost is not None:
            report["cost"] = {
                "currentCents": cost.current_cents,
                "proposedCents": cost.proposed_cents,
                "deltaCents": cost.delta_cents,
                "currency": cost.currency,
            }

    async def _finish(self, ci_sync: CiSync, repository: Repository, report: dict[str, Any]) -> None:
        report["finishedAt"] = utcnow().isoformat()
        report["verdict"] = verdict(report)
        ci_sync.report = report
        ci_sync.verdict = Verdict(report["verdict"])
        succeeded = report["status"] == "succeeded"
        warnings = tuple(f"{t} imported as generic" for t in (report.get("import") or {}).get("unmapped", []))
        findings = (report.get("findings") or {}).get("summary") or {}
        if findings.get("critical") or findings.get("high"):
            warnings += (f"{findings.get('critical', 0)} critical / {findings.get('high', 0)} high findings",)
        async with self._sessions() as session:
            store = self._store(session)
            await store.update_sync(ci_sync)
            await self._sync(session).finish_by_key(
                ci_sync.org_id,
                SyncComponent.GITHUB,
                sync_attempt_key(ci_sync.id),
                SyncFinish(outcome=SyncOutcome.SUCCEEDED, warnings=warnings)
                if succeeded
                else SyncFinish(outcome=SyncOutcome.FAILED, error=report.get("error")),
            )
            await self._audit(session).record(
                AuditEntry(
                    org_id=ci_sync.org_id,
                    actor=ActorRef.model_validate(report["requestedBy"]),
                    action=AuditAction.GIT_SYNC_FINISHED,
                    subject_type="git_sync",
                    subject_id=public_sync_id(ci_sync.id),
                    outcome=AuditOutcome.SUCCESS if succeeded else AuditOutcome.FAILURE,
                    project_id=repository.project_id,
                    architecture_id=repository.architecture_id,
                    detail={
                        "repository": repository.full_name,
                        "commitSha": ci_sync.commit_sha,
                        "verdict": report["verdict"],
                        "proposalId": (report.get("import") or {}).get("proposalId"),
                        "error": report.get("error"),
                    },
                )
            )
            await store.write_event(
                ci_sync.org_id,
                "git.sync.completed" if succeeded else "git.sync.failed",
                ci_sync.id,
                repository.architecture_id,
                {
                    "syncId": public_sync_id(ci_sync.id),
                    "status": report["status"],
                    "verdict": report["verdict"],
                    "proposalId": (report.get("import") or {}).get("proposalId"),
                },
            )
            await session.commit()


def public_sync_id(sync_id: UUID) -> str:
    return encode(IdPrefix.JOB, sync_id)


def start_in_process(runner: RepoSyncRunner, sync_id: UUID) -> None:
    task = asyncio.create_task(runner.run(sync_id), name=f"git-sync-{sync_id}")
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


__all__ = ["RepoSyncRunner", "SyncStepError", "public_sync_id", "start_in_process", "sync_attempt_key"]

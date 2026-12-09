"""The repository-sync job body (in-process task today; a Temporal activity later).

fetch → one sandbox pass (scanners + credential-free plan) → import proposal → diff + cost →
report. Every step's result lands in ``ci_syncs.report`` even when a later step fails, so a failed
sync still shows what it learned (P6).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.session import session_scope
from app.core.ids import IdPrefix, decode, encode
from app.modules.git_integration.domain.entities import CiSync, Repository, SyncLink
from app.modules.git_integration.domain.report import (
    component_diff,
    render_comment,
    render_fix_pr,
    verdict,
)
from app.modules.git_integration.domain.repositories import GitStore
from app.modules.git_integration.domain.value_objects import Verdict
from app.modules.git_integration.ports.outbound import (
    CostReader,
    GraphReader,
    ImportResult,
    PlanImporter,
    ProposalApplier,
    RepoAnalysisRequest,
    RepoAnalysisResult,
    RepoAnalyst,
    RepoPublisher,
    RepoScanner,
    RepoSource,
    VersionLinker,
)
from app.shared.audit import AuditAction, AuditEntry, AuditOutcome, AuditTrail
from app.shared.clock import utcnow
from app.shared.repo_inventory import detect_inventory
from app.shared.sync import SyncComponent, SyncFinish, SyncOutcome, SyncReporter
from app.shared.vocabulary import ActorRef, ActorType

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
        sources: Mapping[str, RepoSource],
        scanner: RepoScanner,
        importer: PlanImporter,
        store: Callable[[AsyncSession], GitStore],
        graphs: Callable[[AsyncSession], GraphReader],
        costs: Callable[[AsyncSession], CostReader],
        sync: Callable[[AsyncSession], SyncReporter],
        audit: Callable[[AsyncSession], AuditTrail],
        publisher: Callable[[AsyncSession], RepoPublisher | None] | None = None,
        analyst: RepoAnalyst | None = None,
        sessions: SessionFactory = session_scope,
        applier: Callable[[AsyncSession], ProposalApplier] | None = None,
        versions: Callable[[AsyncSession], VersionLinker] | None = None,
        guardrails: AutoApplyGuardrails | None = None,
    ) -> None:
        self._sources = sources
        self._scanner = scanner
        self._importer = importer
        self._store = store
        self._graphs = graphs
        self._costs = costs
        self._sync = sync
        self._audit = audit
        self._publisher = publisher
        self._analyst = analyst
        self._sessions = sessions
        self._applier = applier
        self._versions = versions
        self._guardrails = guardrails or AutoApplyGuardrails()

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
        fix: _FixCandidate | None = None
        try:
            fix = await self._execute(ci_sync, repository, report)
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
        await self._finish(ci_sync, repository, report, fix=fix)

    async def _execute(
        self, ci_sync: CiSync, repository: Repository, report: dict[str, Any]
    ) -> _FixCandidate | None:
        assert repository.architecture_id is not None  # noqa: S101 - checked in run()
        actor = ActorRef.model_validate(report["requestedBy"])
        source = self._sources.get(repository.provider.value)
        if source is None:
            raise SyncStepError(
                "fetch", f"no repository source is configured for {repository.provider.value!r}"
            )
        report["step"] = "fetch"
        try:
            snapshot = await source.fetch(
                repository.full_name,
                ref=ci_sync.commit_sha,
                branch=ci_sync.branch or repository.default_branch,
                root_path=repository.root_path,
                installation=repository.installation_ref,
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
            "tree": len(snapshot.tree),
            "skipped": list(snapshot.skipped)[:50],
        }
        inventory = detect_inventory(snapshot.tree or tuple(snapshot.files), snapshot.files)
        report["inventory"] = inventory.to_dict()
        if not snapshot.terraform_files:
            # Not a failure: onboarding designs from the app code and other IaC instead (G1).
            report["import"] = {
                "status": "skipped",
                "reason": "no-terraform",
                "message": "No Terraform under the root path; nothing to import.",
            }
            report.pop("step", None)
            return None

        async with self._sessions() as session:
            head = await self._graphs(session).head(ci_sync.org_id, repository.architecture_id)
        addresses = {address: node.id for node in head for address in node.addresses}

        effective = snapshot.terraform_files
        analysis = await self._analyse(ci_sync, repository, snapshot, report)
        fix = await self._fix_candidate(snapshot, analysis, report)
        if analysis is not None and analysis.files:
            effective = _root_terraform_files(analysis.files, snapshot.root_path) or effective

        # Two Terraform roots, two reconciles: the hand-written root (read-only input, no merge
        # base) and the managed folder the platform writes (merge base: what it last pushed and
        # was merged). Each is planned on its own, so neither sees the other as "removed".
        hand, managed = split_managed(effective, snapshot.files, snapshot.root_path, repository.managed_root)
        passes: list[_ImportPass] = []
        if _has_root_module(hand):
            passes.append(_ImportPass("hand", hand, snapshot.root_path, None))
        if _has_root_module(managed):
            passes.append(
                _ImportPass("managed", managed, repository.managed_root, repository.export_baseline)
            )
        if not passes:
            report["import"] = {
                "status": "skipped",
                "reason": "no-root-module",
                "message": "No Terraform at the root path or in the managed folder; nothing to import.",
            }
            report.pop("step", None)
            return fix

        primary: ImportResult | None = None
        for index, step in enumerate(passes):
            target = report if index == 0 else report.setdefault(step.name, {})
            imported = await self._import_pass(
                ci_sync, repository, snapshot, step, addresses, actor, target, report
            )
            if index == 0:
                ci_sync.import_job_id = imported.import_id
            if primary is None or (primary.proposal_id is None and imported.proposal_id is not None):
                primary = imported
        report["roots"] = [{"name": step.name, "root": step.root} for step in passes]
        report["inSync"] = all(
            (report if index == 0 else report[step.name])["import"].get("inSync")
            for index, step in enumerate(passes)
        )

        report["step"] = "impact"
        if primary is not None and primary.proposal_id is not None:
            await self._impact(ci_sync, primary.proposal_id, head, report)
        report["step"] = "apply"
        await self._auto_apply(ci_sync, repository, snapshot.commit_sha, passes, report)
        await self._advance_cursor(ci_sync, repository, snapshot.commit_sha)
        report.pop("step", None)
        return fix

    async def _import_pass(  # noqa: PLR0917 - one step of _execute, split out for two roots
        self,
        ci_sync: CiSync,
        repository: Repository,
        snapshot: Any,
        step: _ImportPass,
        addresses: dict[str, str],
        actor: ActorRef,
        target: dict[str, Any],
        report: dict[str, Any],
    ) -> ImportResult:
        assert repository.architecture_id is not None  # noqa: S101
        report["step"] = "scan" if step.name == "hand" else f"scan:{step.name}"
        try:
            scan = await self._scanner.scan(
                org_id=ci_sync.org_id,
                project_id=repository.project_id,
                architecture_id=repository.architecture_id,
                actor=actor,
                files=step.files,
                source_addresses=addresses,
            )
        except ValueError as exc:  # SourceScanError: unsafe or oversized input
            raise SyncStepError("scan", str(exc)) from exc
        target["findings"] = {
            "runId": encode(IdPrefix.RUN, scan.run_id),
            "status": scan.status,
            "summary": scan.summary,
            "top": list(scan.top_findings),
        }
        target["plan"] = {"summary": scan.plan_summary, "error": scan.plan_error, "root": step.root}
        if scan.plan is None:
            message = (scan.plan_error or {}).get("message") or "terraform plan failed"
            raise SyncStepError(
                "plan", message, {"planStep": (scan.plan_error or {}).get("step"), "root": step.root}
            )

        report["step"] = "import" if step.name == "hand" else f"import:{step.name}"
        suffix = "" if step.name == "hand" else f"-{step.name}"
        imported = await self._importer.import_plan(
            org_id=ci_sync.org_id,
            project_id=repository.project_id,
            architecture_id=repository.architecture_id,
            actor=actor,
            document=scan.plan,
            idempotency_key=f"git-sync-{ci_sync.id}{suffix}",
            commit_sha=snapshot.commit_sha,
            branch=snapshot.branch,
            root_path=step.root,
            reconcile=True,
            baseline=step.baseline,
        )
        target["import"] = {
            "importId": encode(IdPrefix.IMPORT, imported.import_id),
            "status": imported.status,
            "root": step.root,
            "inSync": imported.in_sync,
            "reconcile": imported.reconcile,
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
        return imported

    # -- G6: apply a clean repository change without a person -------------------------------------

    async def _auto_apply(
        self,
        ci_sync: CiSync,
        repository: Repository,
        commit_sha: str,
        passes: list[_ImportPass],
        report: dict[str, Any],
    ) -> None:
        """Apply each pass's proposal as the system when the change is clean, or hold it.

        Held (a person decides): auto-apply off, not the watched default branch, the first import
        of a binding, a critical finding, too many removals or ops. Conflict: the import touches
        something the platform changed since the last export or the last applied commit.
        """
        pending = [
            (step, (report if index == 0 else report[step.name]))
            for index, step in enumerate(passes)
            if (report if index == 0 else report[step.name])["import"].get("proposalId")
        ]
        if not pending:
            return
        outcome: dict[str, Any] = {"status": "applied", "versions": [], "proposals": []}
        report["autoApply"] = outcome
        hold = await self._hold_reason(ci_sync, repository, pending)
        if hold is not None:
            # Held for a person: name the proposals they review (the UI links them).
            pending_ids = [target["import"]["proposalId"] for _, target in pending]
            outcome.update(status=hold[0], reason=hold[1], pending=pending_ids)
            await self._apply_event(ci_sync, repository, outcome)
            return
        assert self._applier is not None and self._versions is not None  # noqa: S101 - _hold_reason
        assert repository.architecture_id is not None  # noqa: S101
        for step, target in pending:
            proposal_id = decode(target["import"]["proposalId"], IdPrefix.PROPOSAL)
            async with self._sessions() as session:
                store = self._store(session)
                if not await store.lock_repository(repository.id):
                    outcome.update(status="held", reason="export-running")
                    break
                since = await self._since_revision(session, store, repository)
                applied = await self._applier(session).accept(
                    repository.org_id,
                    repository.architecture_id,
                    proposal_id,
                    repository=repository.full_name,
                    since_revision=since,
                )
                if not applied.applied:
                    await session.rollback()
                    outcome.update(
                        status="conflict" if applied.reason == "conflict" else "held",
                        reason=applied.reason,
                        message=applied.message,
                        paths=list(applied.paths)[:50],
                        proposalId=target["import"]["proposalId"],
                    )
                    break
                if applied.version_id is not None:
                    await self._versions(session).link_commit(
                        repository.org_id, repository.architecture_id, applied.version_id, commit_sha
                    )
                    await store.insert_link(
                        SyncLink(
                            org_id=repository.org_id,
                            architecture_id=repository.architecture_id,
                            repository_id=repository.id,
                            version_id=applied.version_id,
                            commit_sha=commit_sha,
                            direction="in",
                            ci_sync_id=ci_sync.id,
                        )
                    )
                    ci_sync.version_id = applied.version_id
                    outcome["versions"].append(encode(IdPrefix.VERSION, applied.version_id))
                outcome["proposals"].append(target["import"]["proposalId"])
                await self._audit(session).record(
                    AuditEntry(
                        org_id=repository.org_id,
                        actor=_AUTO_APPLY_ACTOR,
                        action=AuditAction.GIT_AUTO_APPLIED,
                        subject_type="proposal",
                        subject_id=target["import"]["proposalId"],
                        outcome=AuditOutcome.SUCCESS,
                        project_id=repository.project_id,
                        architecture_id=repository.architecture_id,
                        detail={
                            "repository": repository.full_name,
                            "commitSha": commit_sha,
                            "root": step.root,
                            "reconcile": target["import"].get("reconcile"),
                        },
                    )
                )
                await session.commit()
        await self._apply_event(ci_sync, repository, outcome)

    async def _hold_reason(
        self,
        ci_sync: CiSync,
        repository: Repository,
        pending: list[tuple[_ImportPass, dict[str, Any]]],
    ) -> tuple[str, str] | None:
        if self._applier is None or self._versions is None:
            return "off", "not-configured"
        if not repository.applies:
            return "off", "auto-apply-off"
        if (
            ci_sync.pr_number is not None
            or (ci_sync.branch or repository.default_branch) != repository.default_branch
        ):
            return "held", "not-default-branch"
        if repository.last_exported_version_id is None and repository.last_imported_sha is None:
            return "held", "first-import"  # a person accepts what a binding brings in first
        return _guardrail_reason(pending, self._guardrails)

    async def _since_revision(
        self, session: AsyncSession, store: GitStore, repository: Repository
    ) -> int | None:
        """The newest revision git is known to hold: the last export or the last applied commit.
        Platform edits after it are not in the repository; an import touching them conflicts."""
        assert self._versions is not None and repository.architecture_id is not None  # noqa: S101
        versions = self._versions(session)
        candidates: list[UUID] = []
        if repository.last_exported_version_id is not None:
            candidates.append(repository.last_exported_version_id)
        links = await store.links_for_architecture(repository.org_id, repository.architecture_id, limit=20)
        inbound = next((link for link in links if link.direction == "in"), None)
        if inbound is not None:
            candidates.append(inbound.version_id)
        revisions = [
            revision
            for version_id in candidates
            if (
                revision := await versions.revision_of(
                    repository.org_id, repository.architecture_id, version_id
                )
            )
            is not None
        ]
        return max(revisions) if revisions else None

    async def _apply_event(self, ci_sync: CiSync, repository: Repository, outcome: dict[str, Any]) -> None:
        if outcome["status"] == "off":
            return
        event = {"applied": "git.sync.applied", "conflict": "git.sync.conflict"}.get(
            outcome["status"], "git.sync.held"
        )
        async with self._sessions() as session:
            await self._store(session).write_event(
                repository.org_id,
                event,
                ci_sync.id,
                repository.architecture_id,
                {"syncId": public_sync_id(ci_sync.id), "repository": repository.full_name, **outcome},
            )
            await session.commit()

    async def _advance_cursor(self, ci_sync: CiSync, repository: Repository, commit_sha: str) -> None:
        """The default branch was read up to ``commit_sha`` (PR heads and other branches are not)."""
        if (
            ci_sync.pr_number is not None
            or (ci_sync.branch or repository.default_branch) != repository.default_branch
        ):
            return
        if not commit_sha:
            return
        async with self._sessions() as session:
            store = self._store(session)
            current = await store.get_repository(repository.org_id, repository.id)
            if current is None:
                return
            current.last_imported_sha = commit_sha
            current.updated_at = utcnow()
            await store.update_repository(current)
            await session.commit()
        repository.last_imported_sha = commit_sha

    async def _analyse(
        self,
        ci_sync: CiSync,
        repository: Repository,
        snapshot: Any,
        report: dict[str, Any],
    ) -> RepoAnalysisResult | None:
        """The A9 analyst: explore the checkout, prove the plan, fix what blocks it."""
        if self._analyst is None or not snapshot.terraform_files:
            return None
        report["step"] = "agent"
        requested_by = ActorRef.model_validate(report["requestedBy"])
        try:
            analysis = await self._analyst.analyze(
                RepoAnalysisRequest(
                    org_id=ci_sync.org_id,
                    project_id=repository.project_id,
                    architecture_id=repository.architecture_id or UUID(int=0),
                    actor=requested_by,
                    repository=repository.full_name,
                    ref=snapshot.commit_sha,
                    branch=snapshot.branch,
                    roots=repository.watch_roots,
                    files=dict(snapshot.files),
                    tree=tuple(snapshot.tree),
                    prior_error=(report.get("plan") or {}).get("error", {}).get("message")
                    if isinstance(report.get("plan"), dict)
                    else None,
                )
            )
        except Exception as exc:  # noqa: BLE001 - the agent is an enhancement, never fatal
            report["notes"] = [*report.get("notes", []), f"agent unavailable: {type(exc).__name__}"]
            report["agent"] = {"status": "skipped", "summary": "the agent failed to start"}
            return None
        report["agent"] = {
            "status": analysis.status,
            "summary": analysis.summary,
            "runId": encode(IdPrefix.AGENT_RUN, analysis.run_id) if analysis.run_id else None,
            "steps": [step.action for step in analysis.steps][:40],
            "filesChanged": [
                {
                    "path": change.path,
                    "status": change.status,
                    "added": change.added,
                    "removed": change.removed,
                }
                for change in analysis.changes
            ],
            "error": analysis.error,
        }
        return analysis

    async def _fix_candidate(
        self,
        snapshot: Any,
        analysis: RepoAnalysisResult | None,
        report: dict[str, Any],
    ) -> _FixCandidate | None:
        if analysis is None or analysis.status != "fixed" or not analysis.files:
            return None
        changed = {change.path for change in analysis.changes}
        files = {
            path: content
            for path, content in analysis.files.items()
            if path in changed and path.endswith((".tf", ".tfvars", ".hcl"))
        }
        if not files:
            return None
        report["fixPr"] = {"pending": True}
        return _FixCandidate(
            files=files,
            base_sha=snapshot.commit_sha,
            changes=[
                {"path": c.path, "status": c.status, "added": c.added, "removed": c.removed}
                for c in analysis.changes
            ],
        )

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

    async def _finish(
        self,
        ci_sync: CiSync,
        repository: Repository,
        report: dict[str, Any],
        *,
        fix: _FixCandidate | None = None,
    ) -> None:
        report["finishedAt"] = utcnow().isoformat()
        report["verdict"] = verdict(report)
        succeeded = report["status"] == "succeeded"
        warnings = tuple(f"{t} imported as generic" for t in (report.get("import") or {}).get("unmapped", []))
        findings = (report.get("findings") or {}).get("summary") or {}
        if findings.get("critical") or findings.get("high"):
            warnings += (f"{findings.get('critical', 0)} critical / {findings.get('high', 0)} high findings",)
        async with self._sessions() as session:
            publisher = self._publisher(session) if self._publisher is not None else None
            if fix is not None and publisher is not None:
                report["fixPr"] = await self._open_fix_pr(publisher, ci_sync, repository, report, fix)
            skipped = (report.get("import") or {}).get("status") == "skipped"
            comment = None if skipped else await _post_comment(publisher, ci_sync, repository, report)
            if comment is not None:
                report["comment"] = comment
            ci_sync.report = report
            ci_sync.verdict = Verdict(report["verdict"])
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

    async def _open_fix_pr(
        self,
        publisher: RepoPublisher,
        ci_sync: CiSync,
        repository: Repository,
        report: dict[str, Any],
        fix: _FixCandidate,
    ) -> dict[str, Any]:
        branch = f"octopoda/repo-fix-{public_sync_id(ci_sync.id)[-8:]}-{fix.base_sha[:7]}"
        try:
            result = await publisher.open_fix_pr(
                repository=repository,
                ci_sync_id=ci_sync.id,
                base_sha=fix.base_sha,
                branch=branch,
                files=fix.files,
                title=f"Octopoda: fix the Terraform so it plans ({repository.full_name})",
                body=render_fix_pr(report, architecture=repository.full_name, changes=fix.changes),
            )
        except Exception as exc:  # noqa: BLE001 - a fix PR is a note, never a failed sync
            return {"opened": False, "reason": f"{type(exc).__name__}: {exc}"[:300]}
        return {
            "opened": result.opened,
            "skipped": result.skipped,
            "number": result.number,
            "url": result.url,
            "branch": result.branch or branch,
            "reason": result.reason,
        }


@dataclass(slots=True)
class _FixCandidate:
    files: dict[str, str]
    base_sha: str
    changes: list[dict[str, Any]]


_AUTO_APPLY_ACTOR = ActorRef(type=ActorType.SYSTEM, id="git-auto-apply", name="Octopoda git sync")


@dataclass(frozen=True, slots=True)
class AutoApplyGuardrails:
    """What a merged repository change may do before a person has to look (G6)."""

    max_removals: int = 10
    max_ops: int = 150


@dataclass(frozen=True, slots=True)
class _ImportPass:
    name: str  # 'hand' | 'managed'
    files: dict[str, str]
    root: str  # repository-relative root of the plan
    baseline: dict[str, Any] | None


def _guardrail_reason(
    pending: list[tuple[_ImportPass, dict[str, Any]]], limits: AutoApplyGuardrails
) -> tuple[str, str] | None:
    for _step, target in pending:
        if (target.get("findings") or {}).get("summary", {}).get("critical"):
            return "held", "critical-finding"
        summary = target["import"].get("reconcile") or {}
        removed = int(summary.get("removed") or 0)
        ops = removed + sum(
            int(summary.get(key) or 0) for key in ("added", "updated", "edgesAdded", "edgesRemoved")
        )
        if removed > limits.max_removals:
            return "held", f"removes {removed} components (limit {limits.max_removals})"
        if ops > limits.max_ops:
            return "held", f"{ops} changes (limit {limits.max_ops})"
    return None


def split_managed(
    effective: dict[str, str], repo_files: dict[str, str], root_path: str, managed_root: str
) -> tuple[dict[str, str], dict[str, str]]:
    """``effective`` (relative to ``root_path``) without the managed folder, and the managed
    folder's Terraform (relative to ``managed_root``, read from the repository-wide files)."""
    root = "" if root_path in {"", "."} else root_path.strip("/")
    folder = managed_root.strip("/")
    hand = {
        path: content
        for path, content in effective.items()
        if not _inside(f"{root}/{path}" if root else path, folder)
    }
    return hand, _root_terraform_files(repo_files, folder)


def _inside(path: str, folder: str) -> bool:
    return bool(folder) and (path == folder or path.startswith(f"{folder}/"))


def _has_root_module(files: dict[str, str]) -> bool:
    """At least one ``.tf`` at the top of the root (a folder holding only modules is not a root)."""
    return any("/" not in path and path.endswith(".tf") for path in files)


def _root_terraform_files(files: dict[str, str], root_path: str) -> dict[str, str]:
    """The corrected repo-wide files, re-rooted for the scanners and the importer."""
    root = "" if root_path in {"", "."} else root_path.strip("/")
    found: dict[str, str] = {}
    for path, content in files.items():
        name = path.rsplit("/", 1)[-1]
        if not (name.endswith((".tf", ".tfvars")) or name == ".terraform.lock.hcl"):
            continue
        if root:
            if not path.startswith(f"{root}/"):
                continue
            found[path[len(root) + 1 :]] = content
        else:
            found[path] = content
    return found


async def _post_comment(
    publisher: RepoPublisher | None,
    ci_sync: CiSync,
    repository: Repository,
    report: dict[str, Any],
) -> dict[str, Any] | None:
    """Publish the report on the pull request the sync came from (a note when it fails)."""
    if publisher is None or ci_sync.pr_number is None:
        return None
    markdown = render_comment(
        report,
        architecture=repository.full_name,
        links={
            "Sync": f"/v1/orgs/{encode(IdPrefix.ORGANIZATION, ci_sync.org_id)}/git/syncs/"
            f"{public_sync_id(ci_sync.id)}",
        },
    )
    try:
        result = await publisher.comment(
            repository=repository,
            pr_number=ci_sync.pr_number,
            markdown=markdown,
            ci_sync_id=ci_sync.id,
        )
    except Exception as exc:  # noqa: BLE001 - never fail a sync over its comment
        return {"posted": False, "reason": f"{type(exc).__name__}: {exc}"[:300]}
    return {
        "posted": result.posted,
        "updated": result.updated,
        "skipped": result.skipped,
        "url": result.url,
        "reason": result.reason,
    }


def public_sync_id(sync_id: UUID) -> str:
    return encode(IdPrefix.JOB, sync_id)


def start_in_process(runner: RepoSyncRunner, sync_id: UUID) -> None:
    task = asyncio.create_task(runner.run(sync_id), name=f"git-sync-{sync_id}")
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


__all__ = [
    "AutoApplyGuardrails",
    "RepoSyncRunner",
    "SyncStepError",
    "public_sync_id",
    "split_managed",
    "start_in_process",
    "sync_attempt_key",
]

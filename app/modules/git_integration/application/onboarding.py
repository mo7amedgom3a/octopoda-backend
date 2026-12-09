"""Repository onboarding (G2): connect a repository → understand it → a proposal → an assessment.

snapshot → detect the inventory → **import** (Terraform at the bound root: the first sync,
a reconcile import → proposal) or **design** (no Terraform: a planner run that reads the bound
repository, its app profile and other IaC as design input, asks the requirement choices and
proposes) → **assess** the proposal (an ``assess`` run: sandbox security, cost and levers,
reliability, review verdict) → **report**. Nothing is applied: a person accepts the proposal.

The runner is idempotent and resumable: each step's result is stored on the row before the next
starts, and ``run`` continues from the first missing one. A design run that stops at the choices
(durable agents) leaves the onboarding ``waiting``; reading it later picks up once the run ends.
Agent runs act as the person who started the onboarding (their role and scopes at the time).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.session import session_scope
from app.core.ids import IdPrefix, decode, encode
from app.core.logging import get_logger
from app.modules.git_integration.application.actors import actor_from, actor_snapshot
from app.modules.git_integration.application.runner import RepoSyncRunner, public_sync_id
from app.modules.git_integration.application.services import create_sync_row
from app.modules.git_integration.domain.entities import Onboarding, Repository
from app.modules.git_integration.domain.repositories import GitStore
from app.modules.git_integration.ports.inbound import RepoSnapshotPort
from app.modules.git_integration.ports.outbound import (
    OnboardingAgents,
    OnboardingRunRequest,
    OnboardingRunState,
)
from app.shared.audit import AuditTrail
from app.shared.clock import utcnow
from app.shared.sync import SyncReporter

log = get_logger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]

QUEUED, RUNNING, WAITING, SUCCEEDED, FAILED = "queued", "running", "waiting", "succeeded", "failed"
TERMINAL = frozenset({SUCCEEDED, FAILED})
IMPORT, DESIGN = "import", "design"
_TASKS: set[asyncio.Task[None]] = set()


class OnboardingStepError(Exception):
    def __init__(self, step: str, message: str) -> None:
        super().__init__(message)
        self.step = step
        self.message = message


def public_onboarding_id(onboarding_id: UUID) -> str:
    return encode(IdPrefix.ONBOARDING, onboarding_id)


@dataclass(frozen=True, slots=True)
class OnboardingLimits:
    poll_seconds: float = 2.0
    run_timeout_seconds: float = 900.0


class OnboardingRunner:
    def __init__(
        self,
        *,
        snapshots: RepoSnapshotPort,
        sync_runner: RepoSyncRunner,
        store: Callable[[AsyncSession], GitStore],
        sync: Callable[[AsyncSession], SyncReporter],
        audit: Callable[[AsyncSession], AuditTrail],
        agents: OnboardingAgents | None,
        sessions: SessionFactory = session_scope,
        limits: OnboardingLimits | None = None,
    ) -> None:
        self._snapshots = snapshots
        self._sync_runner = sync_runner
        self._store = store
        self._sync = sync
        self._audit = audit
        self._agents = agents
        self._sessions = sessions
        self._limits = limits or OnboardingLimits()

    async def run(self, onboarding_id: UUID) -> None:
        async with self._sessions() as session:
            store = self._store(session)
            onboarding = await store.get_onboarding(onboarding_id)
            if onboarding is None or onboarding.status in TERMINAL:
                return
            repository = await store.get_repository(onboarding.org_id, onboarding.repository_id)
        if await self._still_waiting(onboarding):
            return
        if repository is None or repository.disconnected_at is not None:
            await self._fail(onboarding, "snapshot", "The repository was disconnected")
            return
        onboarding.status = RUNNING
        await self._save(onboarding)
        try:
            await self._advance(onboarding, repository)
        except OnboardingStepError as exc:
            await self._fail(onboarding, exc.step, exc.message)
        except Exception as exc:  # noqa: BLE001 - a failed onboarding stays visible, never vanishes
            log.warning("git.onboarding.failed", onboarding=str(onboarding.id), error=type(exc).__name__)
            step = str(_report(onboarding).get("step", "onboarding"))
            await self._fail(onboarding, step, f"{type(exc).__name__}: {exc}")

    async def _still_waiting(self, onboarding: Onboarding) -> bool:
        """A design run parked at the choices: nothing to do until the person answers."""
        if onboarding.status != WAITING or onboarding.agent_run_id is None or self._agents is None:
            return False
        state = await self._agents.state(onboarding.agent_run_id)
        return state is not None and state.status == "interrupted"

    # -- the steps --------------------------------------------------------------------------------
    async def _advance(self, onboarding: Onboarding, repository: Repository) -> None:
        report = _report(onboarding)
        if onboarding.inventory is None:
            await self._detect(onboarding, report)
        if onboarding.path == IMPORT and onboarding.ci_sync_id is None:
            await self._import(onboarding, repository, report)
        designing = onboarding.path == DESIGN and onboarding.proposal_id is None
        if designing and not await self._design(onboarding, report):
            return  # waiting for the person's choices
        if onboarding.proposal_id is not None and "assessment" not in report:
            await self._assess(onboarding, report)
        self._finish_report(onboarding, report)
        onboarding.status = SUCCEEDED
        report.pop("step", None)
        await self._save(onboarding, step="report")

    async def _detect(self, onboarding: Onboarding, report: dict[str, Any]) -> None:
        report["step"] = "snapshot"
        await self._save(onboarding, step="snapshot")
        try:
            snapshot = await self._snapshots.snapshot(onboarding.org_id, onboarding.architecture_id)
        except LookupError as exc:
            raise OnboardingStepError("snapshot", "The repository could not be read") from exc
        if snapshot is None:
            raise OnboardingStepError("snapshot", "No repository is bound to this architecture")
        onboarding.inventory = dict(snapshot.inventory)
        report["repository"] = {
            "fullName": snapshot.full_name,
            "branch": snapshot.branch,
            "commitSha": snapshot.commit_sha,
            "rootPath": snapshot.root_path,
            "files": len(snapshot.files),
        }
        onboarding.path = IMPORT if snapshot.inventory.get("hasTerraform") else DESIGN
        await self._save(onboarding, step="detect")

    async def _import(self, onboarding: Onboarding, repository: Repository, report: dict[str, Any]) -> None:
        report["step"] = "import"
        async with self._sessions() as session:
            ci_sync = await create_sync_row(
                self._store(session),
                self._sync(session),
                self._audit(session),
                repository,
                actor=actor_from(onboarding.created_by, onboarding.org_id).actor,
                branch=repository.default_branch,
                commit_sha="",
            )
            onboarding.ci_sync_id = ci_sync.id
            await self._store(session).update_onboarding(onboarding)
            await session.commit()
        await self._sync_runner.run(ci_sync.id)
        async with self._sessions() as session:
            finished = await self._store(session).get_sync(ci_sync.id)
        result = dict((finished.report if finished is not None else None) or {})
        imported = dict(result.get("import") or {})
        report["sync"] = {
            "id": public_sync_id(ci_sync.id),
            "status": result.get("status"),
            "verdict": result.get("verdict"),
            "coverage": imported.get("coverage"),
            "inSync": result.get("inSync"),
            "findings": (result.get("findings") or {}).get("summary"),
            "autoApply": result.get("autoApply"),
        }
        if result.get("status") != SUCCEEDED:
            error = result.get("error") or {}
            raise OnboardingStepError("import", str(error.get("message") or "The first sync failed"))
        if imported.get("status") == "skipped":
            # Terraform exists elsewhere in the repository, not at the bound root: design instead.
            report.setdefault("notes", []).append(
                "No Terraform at the bound root; designing from the repository instead."
            )
            onboarding.path = DESIGN
        elif imported.get("proposalId"):
            onboarding.proposal_id = decode(str(imported["proposalId"]), IdPrefix.PROPOSAL)
        await self._save(onboarding, step="import")

    async def _design(self, onboarding: Onboarding, report: dict[str, Any]) -> bool:
        """``True`` once the planner run ended (with or without a proposal)."""
        report["step"] = "design"
        if self._agents is None:
            raise OnboardingStepError("design", "The agents are not available in this deployment")
        if onboarding.agent_run_id is None:
            ref = await self._agents.start(
                actor_from(onboarding.created_by, onboarding.org_id),
                OnboardingRunRequest(
                    org_id=onboarding.org_id,
                    project_id=onboarding.project_id,
                    architecture_id=onboarding.architecture_id,
                    architecture=str(report.get("architecture") or "architecture"),
                    agent="planner",
                    text=_design_text(report),
                    context={"onboarding": {"id": public_onboarding_id(onboarding.id)}},
                    idempotency_key=f"onboarding-{onboarding.id}-design",
                    title="Repository onboarding: design",
                ),
            )
            onboarding.agent_session_id, onboarding.agent_run_id = ref.session_id, ref.run_id
            await self._save(onboarding, step="design")
        state = await self._wait(onboarding.agent_run_id)
        report["design"] = _run_summary(onboarding.agent_run_id, state)
        if state.status in {"running", "interrupted"}:
            onboarding.status = WAITING
            await self._save(onboarding, step="design")
            return False
        if state.status != SUCCEEDED or state.proposal_id is None:
            message = (state.error or {}).get("message") or state.reply or "The design produced no proposal"
            raise OnboardingStepError("design", str(message)[:500])
        onboarding.proposal_id = state.proposal_id
        await self._save(onboarding, step="design")
        return True

    async def _assess(self, onboarding: Onboarding, report: dict[str, Any]) -> None:
        report["step"] = "assess"
        assert onboarding.proposal_id is not None  # noqa: S101 - the caller checks
        if self._agents is None:
            report["assessment"] = {"skipped": "The agents are not available in this deployment"}
            return
        run_id = report.get("assessRunId")
        if run_id is None:
            ref = await self._agents.start(
                actor_from(onboarding.created_by, onboarding.org_id),
                OnboardingRunRequest(
                    org_id=onboarding.org_id,
                    project_id=onboarding.project_id,
                    architecture_id=onboarding.architecture_id,
                    architecture=str(report.get("architecture") or "architecture"),
                    agent="assess",
                    text="Assess the proposal from the repository onboarding.",
                    context={"proposalId": encode(IdPrefix.PROPOSAL, onboarding.proposal_id)},
                    idempotency_key=f"onboarding-{onboarding.id}-assess",
                    title="Repository onboarding: assessment",
                ),
            )
            run_id = report["assessRunId"] = str(ref.run_id)
            await self._save(onboarding, step="assess")
        state = await self._wait(UUID(str(run_id)))
        assessment = state.report.get("assessment")
        if state.status == SUCCEEDED and isinstance(assessment, dict):
            report["assessment"] = assessment
        else:
            message = (state.error or {}).get("message") or f"the assessment run {state.status}"
            report["assessment"] = {"skipped": str(message)[:300]}
        await self._save(onboarding, step="assess")

    def _finish_report(self, onboarding: Onboarding, report: dict[str, Any]) -> None:
        inventory = onboarding.inventory or {}
        used = "design input" if onboarding.path == DESIGN else "reported, not imported"
        report["otherIac"] = [
            {
                "type": stack.get("type"),
                "root": stack.get("root"),
                "files": stack.get("files"),
                "usedAs": used,
            }
            for stack in inventory.get("stacks") or []
            if isinstance(stack, dict) and not stack.get("importable") and stack.get("type") not in _TOOLING
        ]
        report["proposal"] = (
            {"id": encode(IdPrefix.PROPOSAL, onboarding.proposal_id)} if onboarding.proposal_id else None
        )
        if onboarding.proposal_id is None and onboarding.path == IMPORT:
            report.setdefault("notes", []).append(
                "The architecture already matches the repository: nothing to propose."
            )

    # -- plumbing ---------------------------------------------------------------------------------
    async def _wait(self, run_id: UUID | None) -> OnboardingRunState:
        assert self._agents is not None and run_id is not None  # noqa: S101
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._limits.run_timeout_seconds
        while True:
            state = await self._agents.state(run_id)
            if state is None:
                raise OnboardingStepError("agents", "The agent run disappeared")
            if state.status != "running" or loop.time() >= deadline:
                return state
            await asyncio.sleep(self._limits.poll_seconds)

    async def _save(self, onboarding: Onboarding, *, step: str | None = None) -> None:
        report = _report(onboarding)
        if step is not None:
            steps = report.setdefault("steps", [])
            if not steps or steps[-1].get("step") != step:
                steps.append({"step": step, "at": utcnow().isoformat()})
        onboarding.updated_at = utcnow()
        async with self._sessions() as session:
            store = self._store(session)
            await store.update_onboarding(onboarding)
            await store.write_event(
                onboarding.org_id,
                "git.onboarding.updated",
                onboarding.id,
                onboarding.architecture_id,
                {
                    "onboardingId": public_onboarding_id(onboarding.id),
                    "status": onboarding.status,
                    "path": onboarding.path,
                    "step": step,
                },
            )
            await session.commit()

    async def _fail(self, onboarding: Onboarding, step: str, message: str) -> None:
        report = _report(onboarding)
        report["error"] = {"step": step, "message": message[:2000]}
        report.pop("step", None)
        onboarding.status = FAILED
        await self._save(onboarding, step="failed")


_TOOLING = frozenset({"dockerfile", "ci"})


def _report(onboarding: Onboarding) -> dict[str, Any]:
    if onboarding.report is None:
        onboarding.report = {}
    return onboarding.report


def _design_text(report: dict[str, Any]) -> str:
    repository = (report.get("repository") or {}).get("fullName") or "the bound repository"
    return (
        f"Design the AWS infrastructure for the application in {repository}. "
        "Read the bound repository: its README, manifests, entrypoints and any existing "
        "infrastructure-as-code. Size it from my choices and propose it."
    )


def _run_summary(run_id: UUID | None, state: OnboardingRunState) -> dict[str, Any]:
    return {
        "runId": encode(IdPrefix.AGENT_RUN, run_id) if run_id else None,
        "status": state.status,
        "proposalId": encode(IdPrefix.PROPOSAL, state.proposal_id) if state.proposal_id else None,
        "reply": (state.reply or "")[:1500] or None,
        "error": state.error,
    }


_ACTIVE: set[UUID] = set()


def start_onboarding_in_process(runner: OnboardingRunner, onboarding_id: UUID) -> None:
    """Run (or advance) one onboarding in the background; one task per onboarding at a time."""
    if onboarding_id in _ACTIVE:
        return
    _ACTIVE.add(onboarding_id)
    task = asyncio.create_task(runner.run(onboarding_id), name=f"git-onboarding-{onboarding_id}")
    _TASKS.add(task)

    def _done(finished: asyncio.Task[None]) -> None:
        _TASKS.discard(finished)
        _ACTIVE.discard(onboarding_id)

    task.add_done_callback(_done)


__all__ = [
    "DESIGN",
    "FAILED",
    "IMPORT",
    "QUEUED",
    "RUNNING",
    "SUCCEEDED",
    "WAITING",
    "OnboardingLimits",
    "OnboardingRunner",
    "actor_from",
    "actor_snapshot",
    "public_onboarding_id",
    "start_onboarding_in_process",
]

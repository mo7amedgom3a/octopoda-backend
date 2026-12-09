"""Platform → git: push the applied head version into the binding's managed folder (G5).

One rolling pull request per binding. Each applied version is rendered (module layout, the approved
generation plan), planned credential-free in the sandbox, and committed to the sync branch, with
the folder replaced exactly (files the render no longer produces are deleted). A person merges it.

* **Never broken Terraform.** A plan that fails blocks the push; the export reports why. When no
  plan could run (the sandbox is not available), the push goes ahead and the baseline carries no
  values (the next reconcile then compares against the head graph only).
* **Never outside the managed folder,** never the default branch, never a force-push: the sync
  branch is fast-forwarded while its PR is open, and a fresh ``…/v<seq>`` branch is cut from the
  default branch head otherwise.
* **No ping-pong.** A version that came from git (``source_commit`` set) is marked exported without
  a push. The baseline of the open PR is kept apart (``pending_baseline``) and only becomes the
  reconcile merge base when that PR merges.
* **Without a GitHub App** (mock bindings, local demos) the export is a dry run: rendered, planned
  and recorded, nothing pushed.

Triggered by a sweeper (no outbox consumer exists server-side) and by "Push now".
"""

from __future__ import annotations

import asyncio
import posixpath
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.session import session_scope
from app.core.ids import IdPrefix, encode
from app.core.logging import get_logger
from app.modules.git_integration.domain.entities import PullRequest, Repository, SyncLink
from app.modules.git_integration.domain.repositories import GitStore
from app.modules.git_integration.domain.value_objects import GitProvider, PullRequestState
from app.modules.git_integration.ports.outbound import (
    GitHubWrite,
    HeadVersion,
    ManagedExporter,
    RenderedExport,
    RepoScanner,
    ScanResult,
    VersionLinker,
)
from app.shared.audit import AuditAction, AuditEntry, AuditOutcome, AuditTrail
from app.shared.clock import utcnow
from app.shared.vocabulary import ActorRef, ActorType

log = get_logger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]

SYSTEM_ACTOR = ActorRef(type=ActorType.SYSTEM, id="git-export", name="Octopoda sync")
GENERATED_NOTE = "managed by Octopoda: edit through a reviewed pull request; changes here are imported back"
README_NAME = "README.md"

# outcome statuses
PUSHED = "pushed"
UNCHANGED = "unchanged"
DRY_RUN = "dry-run"
SKIPPED = "skipped"
FAILED = "failed"
#: the version holds nothing the managed folder owns (all of it is the repository's own code)
NOTHING_TO_EXPORT = "nothing-to-export"


class ExportPathError(ValueError):
    """A rendered path would land outside the managed folder."""


@dataclass(frozen=True, slots=True)
class ExportOutcome:
    status: str
    reason: str | None = None
    version_id: UUID | None = None
    seq: int | None = None
    branch: str | None = None
    commit_sha: str | None = None
    pr_number: int | None = None
    pr_url: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def recorded(self) -> bool:
        """The binding's cursor moved (the version counts as exported)."""
        return self.status in {PUSHED, UNCHANGED, DRY_RUN} or self.reason in {"from-git", NOTHING_TO_EXPORT}

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "versionId": encode(IdPrefix.VERSION, self.version_id) if self.version_id else None,
            "seq": self.seq,
            "branch": self.branch,
            "commitSha": self.commit_sha,
            "pullRequest": {"number": self.pr_number, "url": self.pr_url} if self.pr_number else None,
            **({"detail": self.detail} if self.detail else {}),
        }


def managed_files(root: str, files: dict[str, str]) -> dict[str, str]:
    """``files`` (relative to the managed folder) as repository paths under ``root``.

    Refuses absolute paths, ``..`` and anything that normalises outside ``root``: the export
    writes the managed folder and nothing else."""
    base = root.strip("/")
    if not base or base.startswith("..") or posixpath.normpath(base) != base or "\\" in base:
        raise ExportPathError(f"invalid managed folder {root!r}")
    out: dict[str, str] = {}
    for path, content in files.items():
        if not path or path.startswith("/") or "\\" in path or "\x00" in path:
            raise ExportPathError(f"unsafe rendered path {path!r}")
        joined = posixpath.normpath(posixpath.join(base, path))
        if not joined.startswith(base + "/"):
            raise ExportPathError(f"rendered path {path!r} escapes the managed folder")
        out[joined] = content
    return out


def export_readme(binding: Repository, version: RenderedExport) -> str:
    return (
        "# Octopoda managed infrastructure\n\n"
        f"This folder is {GENERATED_NOTE}.\n\n"
        f"- Architecture version: v{version.seq}\n"
        f"- Planned as its own Terraform root (`{binding.managed_root}`).\n"
        "- Terraform outside this folder is read by Octopoda but never written.\n"
    )


def render_export_pr(
    binding: Repository,
    version: RenderedExport,
    *,
    previous_seq: int | None,
    scan: ScanResult | None,
    files: int,
) -> tuple[str, str]:
    """Title and body of the rolling sync PR (plain data in, markdown out)."""
    title = f"Octopoda: sync architecture v{version.seq} to {binding.managed_root}/"
    since = f"v{previous_seq + 1} to v{version.seq}" if previous_seq is not None else f"up to v{version.seq}"
    lines = [
        f"> [!NOTE]\n> Generated by Octopoda. `{binding.managed_root}/` is {GENERATED_NOTE}.",
        "",
        f"**Versions included:** {since} ({len(version.addresses)} resources, {files} files).",
    ]
    if scan is not None:
        summary = scan.plan_summary or {}
        if summary:
            parts = [f"{key} {value}" for key, value in summary.items() if isinstance(value, int)]
            if parts:
                lines.append(f"**Plan (credential-free):** {', '.join(parts)}.")
        severities = ("critical", "high", "medium", "low")
        counts = ", ".join(f"{scan.summary[sev]} {sev}" for sev in severities if scan.summary.get(sev))
        if counts:
            lines.append(f"**Findings:** {counts}.")
        top = [item for item in scan.top_findings if isinstance(item, dict)][:5]
        if top:
            lines.append("")
            lines.append("| Severity | Rule | Title |")
            lines.append("|---|---|---|")
            for item in top:
                lines.append(
                    f"| {item.get('severity', '')} | `{item.get('ruleId', '')}` | "
                    f"{str(item.get('title', '')).replace('|', '/')[:120]} |"
                )
    else:
        lines.append("**Plan:** not run (the sandbox was not available). Review before merging.")
    lines += [
        "",
        "Merging applies nothing to your cloud: it brings the repository in line with the platform.",
        "Edits to this PR are imported back into Octopoda after merge.",
    ]
    return title, "\n".join(lines)


class GitExportRunner:
    def __init__(
        self,
        *,
        exporter: Callable[[AsyncSession], ManagedExporter],
        versions: Callable[[AsyncSession], VersionLinker],
        scanner: RepoScanner,
        store: Callable[[AsyncSession], GitStore],
        audit: Callable[[AsyncSession], AuditTrail],
        github: GitHubWrite | None,
        sessions: SessionFactory = session_scope,
        quiet_seconds: int = 30,
    ) -> None:
        self._exporter = exporter
        self._versions = versions
        self._scanner = scanner
        self._store = store
        self._audit = audit
        self._github = github
        self._sessions = sessions
        self._quiet = timedelta(seconds=max(0, quiet_seconds))
        #: binding → the version whose export failed: the sweeper waits for the next version
        #: (or "Push now") instead of re-planning a broken render every interval.
        self._failed: dict[UUID, UUID] = {}

    # -- entry points ---------------------------------------------------------------------------
    async def sweep(self, *, limit: int = 3) -> list[ExportOutcome]:
        """Export every pushing binding whose head moved (at most ``limit`` pushes per sweep)."""
        async with self._sessions() as session:
            candidates = await self._store(session).export_candidates(limit=50)
        outcomes: list[ExportOutcome] = []
        for binding in candidates:
            if len([o for o in outcomes if o.status in {PUSHED, DRY_RUN, FAILED}]) >= limit:
                break
            outcome = await self.export(binding.org_id, binding.id)
            if outcome.status != SKIPPED:
                outcomes.append(outcome)
        return outcomes

    async def export(
        self, org_id: UUID, repository_id: UUID, *, force: bool = False, actor: ActorRef | None = None
    ) -> ExportOutcome:
        """One export. ``force`` ("Push now") skips the auto-push toggle and the quiet period."""
        async with self._sessions() as lock_session:
            # Held for the whole export: one export (or auto-apply) per binding at a time.
            store = self._store(lock_session)
            if not await store.lock_repository(repository_id):
                return ExportOutcome(SKIPPED, "busy")
            binding = await store.get_repository(org_id, repository_id)
            if binding is None or binding.architecture_id is None or binding.disconnected_at:
                return ExportOutcome(SKIPPED, "unbound")
            if not force and not binding.pushes:
                return ExportOutcome(SKIPPED, "auto-push-off")
            try:
                outcome = await self._export(binding, force=force, actor=actor or SYSTEM_ACTOR)
            except Exception as exc:  # noqa: BLE001 - a failed export is reported, never a crash
                log.warning("git.export.failed", repository=binding.full_name, error=type(exc).__name__)
                outcome = ExportOutcome(FAILED, f"{type(exc).__name__}: {exc}"[:300])
            await lock_session.rollback()  # releases the advisory lock; nothing was written here
        if outcome.status == FAILED and outcome.version_id is not None:
            self._failed[binding.id] = outcome.version_id
        elif outcome.recorded:
            self._failed.pop(binding.id, None)
        if outcome.status != SKIPPED or outcome.reason in {"from-git", NOTHING_TO_EXPORT}:
            await self._record(binding, outcome, actor or SYSTEM_ACTOR)
        return outcome

    # -- the export -----------------------------------------------------------------------------
    async def _export(self, binding: Repository, *, force: bool, actor: ActorRef) -> ExportOutcome:
        assert binding.architecture_id is not None  # noqa: S101 - checked by the caller
        async with self._sessions() as session:
            head = await self._versions(session).latest(binding.org_id, binding.architecture_id)
        skip = self._skip_reason(binding, head, force=force)
        if skip is not None or head is None:
            return ExportOutcome(
                SKIPPED, skip or "no-version", head.id if head else None, head.seq if head else None
            )
        async with self._sessions() as session:
            rendered = await self._exporter(session).render_version(
                binding.org_id, binding.architecture_id, head.id, managed_root=binding.managed_root
            )
        if rendered is None or not rendered.files:
            # Everything in this version is defined by the repository's own Terraform: the
            # managed folder has nothing to hold. The version counts as exported.
            return ExportOutcome(SKIPPED, NOTHING_TO_EXPORT, head.id, head.seq)
        if await self._renders_as_git_holds(binding, rendered):
            # The change is outside the managed folder (the repository's own Terraform, already
            # in git): a pull request would only reformat what git holds. No plan, no push.
            return ExportOutcome(SKIPPED, NOTHING_TO_EXPORT, head.id, head.seq)
        files = dict(rendered.files)
        files.setdefault(README_NAME, export_readme(binding, rendered))
        paths = managed_files(binding.managed_root, files)

        scan, plan_note = await self._plan(binding, rendered, actor)
        if plan_note is not None and plan_note.get("blocking"):
            return ExportOutcome(FAILED, "plan-failed", head.id, head.seq, detail=plan_note)
        async with self._sessions() as session:
            baseline = await self._exporter(session).baseline(
                scan.plan if scan is not None else None, dict(rendered.addresses), dict(rendered.files)
            )
        detail = {"files": len(paths), "resources": len(rendered.addresses), "baseline": baseline}
        if plan_note is not None:
            detail["plan"] = plan_note
        if self._github is None or binding.provider is not GitProvider.GITHUB or not binding.installation_ref:
            return ExportOutcome(DRY_RUN, "no-github-app", head.id, head.seq, detail=detail)
        return await self._push(binding, rendered, head, paths, scan, detail)

    async def _renders_as_git_holds(self, binding: Repository, rendered: RenderedExport) -> bool:
        """The head renders the managed folder exactly as the last version git holds does.

        ``last_exported_version_id`` is what git holds: the last export, or the last version
        applied from git (whose render is git's content in the platform's own layout)."""
        previous_id = binding.last_exported_version_id
        if previous_id is None or previous_id == rendered.version_id:
            return False
        assert binding.architecture_id is not None  # noqa: S101 - checked by the caller
        try:
            async with self._sessions() as session:
                previous = await self._exporter(session).render_version(
                    binding.org_id, binding.architecture_id, previous_id, managed_root=binding.managed_root
                )
        except Exception:  # noqa: BLE001 - unknown: export as usual
            log.warning("git.export.previous_render_failed", repository=binding.full_name)
            return False
        return previous is not None and dict(previous.files) == dict(rendered.files)

    def _skip_reason(self, binding: Repository, head: HeadVersion | None, *, force: bool) -> str | None:
        if head is None:
            return "no-version"
        if head.id == binding.last_exported_version_id and not force:
            return "up-to-date"
        if head.source_commit:
            return "from-git"  # it already is in git: record it, push nothing
        if not force and self._failed.get(binding.id) == head.id:
            return "failed-before"
        if not force and utcnow() - head.created_at < self._quiet:
            return "settling"
        return None

    async def _plan(
        self, binding: Repository, rendered: RenderedExport, actor: ActorRef
    ) -> tuple[ScanResult | None, dict[str, Any] | None]:
        assert binding.architecture_id is not None  # noqa: S101
        addresses = {address: str(component) for address, component in rendered.addresses.items()}
        try:
            scan = await self._scanner.scan(
                org_id=binding.org_id,
                project_id=binding.project_id,
                architecture_id=binding.architecture_id,
                actor=actor,
                files=dict(rendered.files),
                source_addresses=addresses,
                trigger="git-export",
            )
        except ValueError as exc:  # unsafe or oversized input: a render bug, never pushed
            return None, {"blocking": True, "step": "scan", "message": str(exc)[:500]}
        except Exception as exc:  # noqa: BLE001 - the sandbox is down: push without values
            return None, {"blocking": False, "step": "sandbox", "message": f"{type(exc).__name__}"}
        if scan.plan is None:
            error = scan.plan_error or {}
            step = str(error.get("step") or "plan")
            message = str(error.get("message") or "terraform plan failed")[:1000]
            # Only Terraform's verdict blocks; an unavailable runner does not.
            blocking = step in {"fmt", "init", "validate", "plan"} and "unavailable" not in message.lower()
            return (scan if not blocking else None), {"blocking": blocking, "step": step, "message": message}
        return scan, None

    async def _push(  # noqa: PLR0917 - one internal step, every argument is distinct
        self,
        binding: Repository,
        rendered: RenderedExport,
        head: HeadVersion,
        paths: dict[str, str],
        scan: ScanResult | None,
        detail: dict[str, Any],
    ) -> ExportOutcome:
        assert self._github is not None and binding.installation_ref is not None  # noqa: S101
        github, installation = self._github, binding.installation_ref
        branch = binding.rolling_branch
        async with self._sessions() as session:
            open_pr = await self._store(session).pull_request_for_branch(binding.id, branch)
        branch_sha = await github.head_sha(
            installation=installation, full_name=binding.full_name, branch=branch
        )
        if branch_sha and not (open_pr is not None and open_pr.state is PullRequestState.OPEN):
            # The last sync PR merged or closed: never rewrite that branch, cut a new one.
            # A sibling, never nested: git cannot hold both ``a/b`` and ``a/b/v8``.
            branch = f"{_branch_stem(branch)}-v{rendered.seq}"
            branch_sha = await github.head_sha(
                installation=installation, full_name=binding.full_name, branch=branch
            )
        base = branch_sha or await github.head_sha(
            installation=installation, full_name=binding.full_name, branch=binding.default_branch
        )
        if not base:
            return ExportOutcome(FAILED, "no-default-branch", head.id, head.seq, branch=branch, detail=detail)
        commit = await github.commit_files(
            installation=installation,
            full_name=binding.full_name,
            base_sha=base,
            branch=branch,
            files=paths,
            message=f"Octopoda: sync architecture v{rendered.seq} to {binding.managed_root}/",
            replace_prefix=binding.managed_root,
        )
        if commit == base and branch_sha is None:
            # The default branch already holds exactly this render: nothing to review.
            return ExportOutcome(
                UNCHANGED, "already-in-git", head.id, head.seq, branch=None, commit_sha=base, detail=detail
            )
        previous = binding.export_baseline or {}
        title, body = render_export_pr(
            binding,
            rendered,
            previous_seq=_int(previous.get("seq")),
            scan=scan,
            files=len(paths),
        )
        ref = await github.open_pull_request(
            installation=installation,
            full_name=binding.full_name,
            head=branch,
            base=binding.default_branch,
            title=title,
            body=body,
        )
        return ExportOutcome(
            PUSHED,
            None,
            head.id,
            head.seq,
            branch=branch,
            commit_sha=commit,
            pr_number=ref.number,
            pr_url=ref.url,
            detail=detail,
        )

    # -- bookkeeping ----------------------------------------------------------------------------
    async def _record(self, binding: Repository, outcome: ExportOutcome, actor: ActorRef) -> None:
        assert binding.architecture_id is not None  # noqa: S101
        detail = dict(outcome.detail)
        baseline = detail.pop("baseline", None)
        if isinstance(baseline, dict) and outcome.seq is not None:
            baseline = {**baseline, "seq": outcome.seq}
        async with self._sessions() as session:
            store = self._store(session)
            current = await store.get_repository(binding.org_id, binding.id)
            if current is None:
                return
            if outcome.recorded and outcome.version_id is not None:
                current.last_exported_version_id = outcome.version_id
                if outcome.status == PUSHED:
                    current.last_exported_sha = outcome.commit_sha
                    current.sync_branch = outcome.branch
                    current.pending_baseline = baseline
                elif outcome.status in {UNCHANGED, DRY_RUN}:
                    # Nothing waits for review: what is (or would be) in git is the merge base.
                    current.export_baseline = baseline
                    current.pending_baseline = None
                    if outcome.commit_sha:
                        current.last_exported_sha = outcome.commit_sha
                current.updated_at = utcnow()
                await store.update_repository(current)
            if outcome.status == PUSHED and outcome.version_id and outcome.commit_sha:
                await store.insert_link(
                    SyncLink(
                        org_id=current.org_id,
                        architecture_id=binding.architecture_id,
                        repository_id=current.id,
                        version_id=outcome.version_id,
                        commit_sha=outcome.commit_sha,
                        direction="out",
                        pr_number=outcome.pr_number,
                    )
                )
                await self._track_pr(store, current, outcome)
            if outcome.status != SKIPPED:
                await store.write_event(
                    current.org_id,
                    "git.export.completed" if outcome.status != FAILED else "git.export.failed",
                    current.id,
                    binding.architecture_id,
                    {
                        "architectureId": encode(IdPrefix.ARCHITECTURE, binding.architecture_id),
                        "repository": current.full_name,
                        **outcome.to_dict(),
                        **({"detail": detail} if detail else {}),
                    },
                )
                await self._audit(session).record(
                    AuditEntry(
                        org_id=current.org_id,
                        actor=actor,
                        action=AuditAction.GIT_EXPORTED,
                        subject_type="git_repository",
                        subject_id=current.full_name,
                        outcome=AuditOutcome.FAILURE if outcome.status == FAILED else AuditOutcome.SUCCESS,
                        project_id=current.project_id,
                        architecture_id=binding.architecture_id,
                        detail={
                            "repository": current.full_name,
                            "status": outcome.status,
                            "reason": outcome.reason,
                            "seq": outcome.seq,
                            "branch": outcome.branch,
                            "commitSha": outcome.commit_sha,
                            "pullRequest": outcome.pr_number,
                        },
                    )
                )
            await session.commit()

    @staticmethod
    async def _track_pr(store: GitStore, binding: Repository, outcome: ExportOutcome) -> None:
        if outcome.pr_number is None or outcome.branch is None:
            return
        now = utcnow()
        existing = await store.find_pull_request(binding.org_id, binding.id, outcome.pr_number)
        if existing is None:
            await store.insert_pull_request(
                PullRequest(
                    org_id=binding.org_id,
                    repository_id=binding.id,
                    version_id=outcome.version_id,
                    number=outcome.pr_number,
                    url=outcome.pr_url,
                    branch=outcome.branch,
                    base_branch=binding.default_branch,
                    state=PullRequestState.OPEN,
                    head_sha=outcome.commit_sha,
                    opened_at=now,
                )
            )
            return
        existing.state = PullRequestState.OPEN
        existing.url = outcome.pr_url or existing.url
        existing.head_sha = outcome.commit_sha or existing.head_sha
        existing.version_id = outcome.version_id or existing.version_id
        existing.updated_at = now
        await store.update_pull_request(existing)


def _branch_stem(branch: str) -> str:
    """``octopoda/sync/ab12cd34-v7`` → ``octopoda/sync/ab12cd34`` (a cut branch's root)."""
    head, _, tail = branch.rpartition("-v")
    return head if head and tail.isdigit() else branch


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


_TASKS: set[asyncio.Task[ExportOutcome]] = set()


def start_export(runner: GitExportRunner, org_id: UUID, repository_id: UUID, *, actor: ActorRef) -> None:
    """ "Push now" in-process (the result arrives as ``git.export.completed``/``failed``)."""
    task = asyncio.create_task(
        runner.export(org_id, repository_id, force=True, actor=actor), name=f"git-export-{repository_id}"
    )
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


async def run_export_sweeper(runner: GitExportRunner, *, interval_seconds: float, max_per_sweep: int) -> None:
    """The worker loop: one sweep every ``interval_seconds``; errors are logged, never fatal."""
    while True:
        try:
            outcomes = await runner.sweep(limit=max_per_sweep)
            for outcome in outcomes:
                log.info("git.export.swept", status=outcome.status, reason=outcome.reason, seq=outcome.seq)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop outlives one bad sweep
            log.warning("git.export.sweep_failed", error=type(exc).__name__)
        await asyncio.sleep(interval_seconds)


__all__ = [
    "ExportOutcome",
    "ExportPathError",
    "GitExportRunner",
    "managed_files",
    "render_export_pr",
    "run_export_sweeper",
    "start_export",
]

"""Git integration use cases: install the App, bind a repository, start/read syncs, render comments."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import idempotency as keys
from app.core.errors import ConflictError, OctopodaError
from app.core.ids import IdPrefix, decode, encode
from app.modules.git_integration.application import policy
from app.modules.git_integration.application.actors import actor_snapshot
from app.modules.git_integration.application.install_state import InstallStateSigner
from app.modules.git_integration.application.policy import InvalidGitRequestError
from app.modules.git_integration.application.runner import (
    RepoSyncRunner,
    public_sync_id,
    start_in_process,
    sync_attempt_key,
)
from app.modules.git_integration.application.sync_state import SyncState, derive_state
from app.modules.git_integration.domain.entities import (
    CiSync,
    Installation,
    Onboarding,
    PullRequest,
    Repository,
)
from app.modules.git_integration.domain.report import render_comment, render_proposal_pr
from app.modules.git_integration.domain.repositories import GitStore
from app.modules.git_integration.domain.value_objects import (
    GitProvider,
    InstallationStatus,
    PullRequestState,
)
from app.modules.git_integration.ports.outbound import (
    GitHubApp,
    GitHubRepository,
    GitHubWrite,
    HeadVersion,
    OpenProposals,
    ProposalRenderer,
    RepoPublisher,
    RepoSource,
    VersionLinker,
)
from app.shared.audit import AuditAction, AuditEntry, AuditTrail
from app.shared.authz import ActorContext
from app.shared.clock import utcnow
from app.shared.pagination import CursorKey, clamp_limit, decode_cursor, encode_cursor
from app.shared.sync import SyncComponent, SyncReporter, SyncStart
from app.shared.vocabulary import ActorRef, ActorType

MAX_IDEMPOTENCY_KEY = 255
_ONBOARDING_IN_FLIGHT = frozenset({"queued", "running", "waiting"})
#: A queued/running onboarding not updated for this long was lost (a restart): a new one may start.
ONBOARDING_STALE_AFTER = timedelta(minutes=45)
REPEAT_WINDOW = timedelta(minutes=10)
GITHUB_ACTOR = ActorRef(type=ActorType.CI, id="github", name="GitHub")
INSTALL_STATE_SCOPE = "git:install-state"
GITHUB_APP_HOST = "https://github.com"


@dataclass(frozen=True, slots=True)
class ArchitectureRef:
    """Tenant facts for one architecture, resolved by the route (no projects import)."""

    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    slug: str


@dataclass(frozen=True, slots=True)
class SyncPage:
    data: tuple[CiSync, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class SyncView:
    repository: Repository
    state: SyncState
    sync_pr: PullRequest | None
    auto_apply: dict[str, Any] | None = None  # the last default-branch sync's auto-apply outcome


@dataclass(frozen=True, slots=True)
class InstallUrl:
    url: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class InstallationView:
    installation: Installation
    bound_repositories: int


@dataclass(frozen=True, slots=True)
class InstallCompletion:
    installation: Installation
    redirect_url: str | None


class GitService:
    def __init__(
        self,
        session: AsyncSession,
        store: GitStore,
        *,
        sources: Mapping[str, RepoSource],
        runner: RepoSyncRunner,
        audit: AuditTrail,
        sync: SyncReporter,
        github: GitHubApp | None = None,
        install_state: InstallStateSigner | None = None,
        app_slug: str = "",
        setup_redirect_url: str | None = None,
        renderer: ProposalRenderer | None = None,
        publisher: RepoPublisher | None = None,
        writer: GitHubWrite | None = None,
        versions: VersionLinker | None = None,
        onboard: Callable[[UUID], None] | None = None,
        proposals: OpenProposals | None = None,
    ) -> None:
        self._session = session
        self._store = store
        self._sources = sources
        self._runner = runner
        self._audit = audit
        self._sync = sync
        self._github = github
        self._install_state = install_state
        self._app_slug = app_slug
        self._setup_redirect_url = setup_redirect_url
        self._renderer = renderer
        self._publisher = publisher
        self._writer = writer
        self._versions = versions
        self._onboard = onboard
        self._proposals = proposals

    # -- sources ----------------------------------------------------------------------------------

    @property
    def github_configured(self) -> bool:
        return self._github_enabled()

    async def available(self) -> dict[str, list[str]]:
        """Repositories each source can serve. GitHub is empty here: the picker lists one
        installation's repositories instead of every installation of every account."""
        listed: dict[str, list[str]] = {}
        for provider, source in self._sources.items():
            listed[provider] = [] if provider == GitProvider.GITHUB.value else await source.repositories()
        return listed

    # -- GitHub App installation ------------------------------------------------------------------

    async def start_install(self, actor: ActorContext, scope: ArchitectureRef) -> InstallUrl:
        """The App install URL, carrying a signed, single-use state for this architecture."""
        policy.require_admin(actor)
        if not self._github_enabled():
            raise InvalidGitRequestError(
                "The GitHub App is not configured on this deployment",
                code=policy.ERROR_NOT_CONFIGURED,
            )
        assert self._install_state is not None  # noqa: S101 - checked by _github_enabled
        state, expires_at = self._install_state.issue(
            org_id=scope.org_id,
            project_id=scope.project_id,
            architecture_id=scope.architecture_id,
            actor_id=actor.actor.id,
        )
        return InstallUrl(
            url=f"{GITHUB_APP_HOST}/apps/{self._app_slug}/installations/new?state={state}",
            expires_at=expires_at,
        )

    async def complete_install(self, *, external_id: str, state_token: str) -> InstallCompletion:
        """GitHub's Setup URL callback: record the installation, consume the state, redirect back."""
        if not self._github_enabled():
            raise InvalidGitRequestError(
                "The GitHub App is not configured on this deployment",
                code=policy.ERROR_NOT_CONFIGURED,
            )
        assert self._install_state is not None  # noqa: S101 - checked by _github_enabled
        assert self._github is not None  # noqa: S101 - checked by _github_enabled
        state = self._install_state.verify(state_token)
        await self._consume_state(state.org_id, state.jti)
        account = next(
            (item for item in await self._github.installations() if item.external_id == external_id),
            None,
        )
        if account is None:
            raise InvalidGitRequestError(
                "GitHub did not report that installation for this App",
                code=policy.ERROR_INSTALLATION,
            )
        installation = await self._store.get_installation_by_external(
            state.org_id, GitProvider.GITHUB.value, external_id
        )
        if installation is None:
            claimed = await self._store.find_installation_by_external(GitProvider.GITHUB.value, external_id)
            if claimed is not None:
                raise ConflictError(
                    "This GitHub installation is already connected to another workspace",
                    code=policy.ERROR_INSTALLATION_CLAIMED,
                )
        now = utcnow()
        if installation is None:
            installation = Installation(
                org_id=state.org_id,
                provider=GitProvider.GITHUB,
                external_id=external_id,
                account_login=account.account_login,
                account_type=account.account_type,
                status=InstallationStatus.SUSPENDED if account.suspended else InstallationStatus.ACTIVE,
            )
        else:
            installation.account_login = account.account_login
            installation.account_type = account.account_type
            installation.status = (
                InstallationStatus.SUSPENDED if account.suspended else InstallationStatus.ACTIVE
            )
            installation.updated_at = now
        installation = await self._store.upsert_installation(installation)
        await self._audit.record(
            AuditEntry(
                org_id=state.org_id,
                actor=ActorRef(type=ActorType.USER, id=state.actor_id),
                action=AuditAction.GIT_INSTALLATION_CHANGED,
                subject_type="git_installation",
                subject_id=str(installation.id),
                project_id=state.project_id,
                architecture_id=state.architecture_id,
                detail={
                    "account": installation.account_login,
                    "status": installation.status.value,
                    "action": "connected",
                },
            )
        )
        public = encode(IdPrefix.GIT_INSTALLATION, installation.id)
        return InstallCompletion(
            installation=installation,
            redirect_url=self._redirect(installation=public, architecture=state.architecture_id),
        )

    async def list_installations(self, actor: ActorContext) -> list[InstallationView]:
        policy.require_admin(actor)
        installations = await self._store.list_installations(actor.org_id)
        views: list[InstallationView] = []
        for installation in installations:
            bound = await self._store.repositories_for_installation(actor.org_id, installation.id)
            views.append(InstallationView(installation=installation, bound_repositories=len(bound)))
        return views

    async def installation_repositories(
        self, actor: ActorContext, installation_id: UUID
    ) -> list[GitHubRepository]:
        """The repository picker: what this installation can see, resolved server-side."""
        policy.require_admin(actor)
        installation = await self._installation_or_404(actor, installation_id)
        if self._github is None:
            raise InvalidGitRequestError(
                "The GitHub App is not configured on this deployment",
                code=policy.ERROR_NOT_CONFIGURED,
            )
        return await self._github.repositories(installation.external_id)

    # -- binding ----------------------------------------------------------------------------------

    async def connect(
        self,
        actor: ActorContext,
        scope: ArchitectureRef,
        *,
        provider: str,
        full_name: str,
        branch: str,
        root_path: str,
        root_paths: list[str] | None = None,
        branches: list[str] | None = None,
        installation: str | None = None,
    ) -> Repository:
        policy.require_admin(actor)
        source = self._sources.get(provider)
        if source is None:
            raise InvalidGitRequestError(
                f"Unsupported provider {provider!r}", details={"providers": sorted(self._sources)}
            )
        root = policy.clean_root(root_path)
        roots = policy.clean_roots(root_paths or [], primary=root)
        watched = policy.clean_branches(branches or [], default=branch)

        installation_row: Installation | None = None
        if provider == GitProvider.GITHUB.value:
            installation_row = await self._require_installation(actor, installation, full_name)
            branch = await self._github_default_branch(installation_row, full_name) or branch
            if branches is not None and branch not in watched:
                watched = (*watched, branch)
        elif not await source.exists(full_name):
            raise InvalidGitRequestError(f"Repository {full_name!r} is not available from {provider}")

        if await self._store.binding_for_architecture(scope.org_id, scope.architecture_id) is not None:
            raise ConflictError(
                "This architecture is already bound to a repository", code=policy.ERROR_CONFLICT
            )
        existing = await self._store.find_repository(scope.project_id, provider, full_name, root)
        now = utcnow()
        if existing is not None:
            if existing.disconnected_at is None and existing.architecture_id not in (
                None,
                scope.architecture_id,
            ):
                raise ConflictError(
                    "This repository path is already bound to another architecture",
                    code=policy.ERROR_CONFLICT,
                )
            existing.architecture_id = scope.architecture_id
            existing.default_branch = branch
            existing.root_paths = roots
            existing.branches = watched
            existing.installation_id = installation_row.id if installation_row else None
            existing.installation_ref = installation_row.external_id if installation_row else None
            existing.disconnected_at = None
            existing.updated_at = now
            await self._store.update_repository(existing)
            repository = existing
        else:
            repository = Repository(
                org_id=scope.org_id,
                project_id=scope.project_id,
                architecture_id=scope.architecture_id,
                provider=GitProvider(provider),
                full_name=full_name,
                root_path=root,
                root_paths=roots,
                branches=watched,
                default_branch=branch,
                installation_id=installation_row.id if installation_row else None,
                installation_ref=installation_row.external_id if installation_row else None,
            )
            await self._store.insert_repository(repository)
        await self._record(actor, scope, AuditAction.GIT_REPOSITORY_CONNECTED, repository)
        return repository

    async def binding(self, actor: ActorContext, scope: ArchitectureRef) -> Repository:
        policy.require_read(actor)
        repository = await self._store.binding_for_architecture(scope.org_id, scope.architecture_id)
        if repository is None:
            raise policy.not_found("Repository binding")
        return repository

    async def disconnect(self, actor: ActorContext, scope: ArchitectureRef) -> None:
        policy.require_admin(actor)
        repository = await self._store.binding_for_architecture(scope.org_id, scope.architecture_id)
        if repository is None:
            raise policy.not_found("Repository binding")
        repository.disconnected_at = repository.updated_at = utcnow()
        await self._store.update_repository(repository)
        await self._record(actor, scope, AuditAction.GIT_REPOSITORY_DISCONNECTED, repository)

    # -- two-way sync ---------------------------------------------------------------------------

    async def sync_state(self, actor: ActorContext, scope: ArchitectureRef) -> SyncView:
        """Where the binding stands: platform head vs last export, branch head vs last import."""
        repository = await self.binding(actor, scope)
        head: HeadVersion | None = None
        if self._versions is not None:
            head = await self._versions.latest(scope.org_id, scope.architecture_id)
        branch_sha: str | None = None
        if self._writer is not None and repository.installation_ref:
            try:
                branch_sha = await self._writer.head_sha(
                    installation=repository.installation_ref,
                    full_name=repository.full_name,
                    branch=repository.default_branch,
                )
            except Exception:  # noqa: BLE001 - GitHub down: the state is computed without it
                branch_sha = None
        sync_pr = await self._store.pull_request_for_branch(repository.id, repository.rolling_branch)
        applied = await self._last_auto_apply(repository)
        if applied is not None and await self._settled(scope, applied):
            applied["resolved"] = True  # a person decided every proposal it waited on
        status = None if (applied or {}).get("resolved") else (applied or {}).get("status")
        state = derive_state(
            repository, head, branch_sha, conflict=status == "conflict", held=status == "held"
        )
        return SyncView(repository=repository, state=state, sync_pr=sync_pr, auto_apply=applied)

    async def _settled(self, scope: ArchitectureRef, applied: dict[str, Any]) -> bool:
        """A held or conflicting merge is settled once none of its proposals is still open
        (accepted or rejected on the platform). Unknown (no port, no ids): not settled."""
        if applied.get("status") not in {"held", "conflict"} or self._proposals is None:
            return False
        waiting = [*(applied.get("pending") or []), applied.get("proposalId")]
        ids: set[UUID] = set()
        for value in waiting:
            if isinstance(value, str):
                try:
                    ids.add(decode(value, IdPrefix.PROPOSAL))
                except ValueError:
                    continue
        if not ids:
            return False
        try:
            still_open = await self._proposals.open_ids(scope.org_id, scope.architecture_id)
        except Exception:  # noqa: BLE001 - the warehouse is down: keep the stored outcome
            return False
        return not (ids & still_open)

    async def _last_auto_apply(self, repository: Repository) -> dict[str, Any] | None:
        """What happened to the newest finished sync of the default branch (G6), if it imported."""
        for item in await self._store.list_syncs(repository.org_id, repository.id, after=None, limit=10):
            report = item.report or {}
            if (
                item.pr_number is not None
                or (item.branch or repository.default_branch) != repository.default_branch
            ):
                continue
            if report.get("status") not in {"succeeded", "failed"}:
                continue
            applied = report.get("autoApply")
            return dict(applied) if isinstance(applied, dict) else None
        return None

    async def update_sync_settings(
        self,
        actor: ActorContext,
        scope: ArchitectureRef,
        *,
        auto_push: bool | None = None,
        auto_apply: bool | None = None,
        managed_path: str | None = None,
    ) -> Repository:
        policy.require_admin(actor)
        repository = await self._store.binding_for_architecture(scope.org_id, scope.architecture_id)
        if repository is None:
            raise policy.not_found("Repository binding")
        if auto_push is not None:
            repository.auto_push = auto_push
        if auto_apply is not None:
            repository.auto_apply = auto_apply
        if managed_path is not None:
            folder = policy.clean_root(managed_path)
            root = policy.clean_root(repository.root_path)
            if folder in {"", policy.ROOT_EVERYTHING} or folder == root:
                raise InvalidGitRequestError(
                    "managedPath must be its own folder (not the repository root or the Terraform root)"
                )
            if folder != repository.managed_root:
                # A new folder starts empty: the old merge base describes the old folder.
                repository.export_baseline = None
                repository.pending_baseline = None
                repository.last_exported_version_id = None
            repository.managed_path = folder
        repository.updated_at = utcnow()
        await self._store.update_repository(repository)
        await self._audit.record(
            AuditEntry(
                org_id=scope.org_id,
                actor=actor.actor,
                action=AuditAction.GIT_SYNC_SETTINGS_CHANGED,
                subject_type="repository",
                subject_id=str(repository.id),
                project_id=scope.project_id,
                architecture_id=scope.architecture_id,
                detail={
                    "fullName": repository.full_name,
                    "settings": {
                        "autoPush": repository.pushes,
                        "autoApply": repository.applies,
                        "managedPath": repository.managed_root,
                    },
                },
            )
        )
        return repository

    async def require_export(self, actor: ActorContext, scope: ArchitectureRef) -> Repository:
        """ "Push now": an engineer may push the head version (whatever ``auto_push`` says)."""
        policy.require_sync(actor)
        repository = await self._store.binding_for_architecture(scope.org_id, scope.architecture_id)
        if repository is None:
            raise policy.not_found("Repository binding")
        return repository

    # -- onboarding (G2) ------------------------------------------------------------------------

    async def start_onboarding(
        self, actor: ActorContext, scope: ArchitectureRef, *, idempotency_key: str
    ) -> tuple[Onboarding, bool]:
        """Understand the bound repository: import its Terraform or design from it, then assess.

        One onboarding at a time per architecture: while one is in flight it is returned again.
        ``True`` means nothing new was started (a replayed key or one already in flight).
        """
        policy.require_sync(actor)
        if not idempotency_key or len(idempotency_key) > MAX_IDEMPOTENCY_KEY:
            raise InvalidGitRequestError("An Idempotency-Key header (1..255 chars) is required")
        if self._onboard is None:
            raise InvalidGitRequestError("Repository onboarding is not available in this deployment")
        repository = await self._store.binding_for_architecture(scope.org_id, scope.architecture_id)
        if repository is None:
            raise policy.not_found("Repository binding")
        key = f"{scope.architecture_id}:{idempotency_key}"[:MAX_IDEMPOTENCY_KEY]
        replayed = await self._store.onboarding_by_key(scope.org_id, key)
        if replayed is not None:
            return replayed, True
        current = await self._store.latest_onboarding(scope.org_id, scope.architecture_id)
        if current is not None and _in_flight(current):
            return current, True
        onboarding = Onboarding(
            org_id=scope.org_id,
            project_id=scope.project_id,
            architecture_id=scope.architecture_id,
            repository_id=repository.id,
            created_by=actor_snapshot(actor),
            report={"architecture": scope.slug},
            idempotency_key=key,
        )
        stored = await self._store.insert_onboarding(onboarding)
        if stored.id != onboarding.id:
            return stored, True
        await self._audit.record(
            AuditEntry(
                org_id=scope.org_id,
                actor=actor.actor,
                action=AuditAction.GIT_ONBOARDING_STARTED,
                subject_type="onboarding",
                subject_id=str(stored.id),
                project_id=scope.project_id,
                architecture_id=scope.architecture_id,
                detail={
                    "repository": repository.full_name,
                    "onboardingId": encode(IdPrefix.ONBOARDING, stored.id),
                },
            )
        )
        return stored, False

    async def latest_onboarding(self, actor: ActorContext, scope: ArchitectureRef) -> Onboarding:
        """The latest onboarding; one parked at the design choices is advanced once its run moves."""
        policy.require_read(actor)
        onboarding = await self._store.latest_onboarding(scope.org_id, scope.architecture_id)
        if onboarding is None:
            raise policy.not_found("Onboarding")
        if onboarding.status == "waiting":
            self.run_onboarding(onboarding)
        return onboarding

    def run_onboarding(self, onboarding: Onboarding) -> None:
        if self._onboard is not None:
            self._onboard(onboarding.id)

    # -- syncs ------------------------------------------------------------------------------------

    async def start_sync(
        self,
        actor: ActorContext,
        scope: ArchitectureRef,
        *,
        branch: str | None,
        idempotency_key: str,
        commit_sha: str | None = None,
        pr_number: int | None = None,
    ) -> tuple[CiSync, bool]:
        policy.require_sync(actor)
        if not idempotency_key or len(idempotency_key) > MAX_IDEMPOTENCY_KEY:
            raise InvalidGitRequestError("An Idempotency-Key header (1..255 chars) is required")
        repository = await self._store.binding_for_architecture(scope.org_id, scope.architecture_id)
        if repository is None:
            raise policy.not_found("Repository binding")
        key_scope = f"POST /v1/architectures/{scope.architecture_id}/git/syncs"
        payload = f"{repository.id}:{branch or ''}:{commit_sha or ''}"
        request_hash = hashlib.sha256(payload.encode()).hexdigest()
        stored = await keys.get_response(
            self._session, org_id=scope.org_id, scope=key_scope, key=idempotency_key
        )
        if stored is not None:
            if stored.request_hash != request_hash:
                raise ConflictError(
                    "This Idempotency-Key was used for a different sync", code=policy.ERROR_IDEMPOTENCY
                )
            sync_id = decode(str((stored.response or {}).get("syncId")), IdPrefix.JOB)
            replayed = await self._store.get_sync(sync_id)
            if replayed is not None:
                return replayed, True
        ci_sync = await self._create_sync(
            repository,
            actor=actor.actor,
            branch=branch or repository.default_branch,
            commit_sha=commit_sha or "",
            pr_number=pr_number,
        )
        await keys.store_response(
            self._session,
            org_id=scope.org_id,
            scope=key_scope,
            key=idempotency_key,
            request_hash=request_hash,
            response={"syncId": public_sync_id(ci_sync.id)},
        )
        return ci_sync, False

    async def sync_from_event(
        self,
        repository: Repository,
        *,
        branch: str,
        commit_sha: str,
        pr_number: int | None = None,
        base_commit: str | None = None,
        actor: ActorRef = GITHUB_ACTOR,
    ) -> tuple[CiSync, bool]:
        """A webhook-triggered sync: already authenticated as GitHub, so no role check.

        The same commit delivered twice (a replay, or a push and its PR event) reuses the sync
        started in the last ten minutes instead of scanning the same tree again.
        """
        recent = await self._store.recent_sync(
            repository.org_id, repository.id, commit_sha, since=utcnow() - REPEAT_WINDOW
        )
        if recent is not None:
            return recent, True
        ci_sync = await self._create_sync(
            repository,
            actor=actor,
            branch=branch,
            commit_sha=commit_sha,
            pr_number=pr_number,
            base_commit=base_commit,
        )
        return ci_sync, False

    async def _create_sync(
        self,
        repository: Repository,
        *,
        actor: ActorRef,
        branch: str,
        commit_sha: str,
        pr_number: int | None = None,
        base_commit: str | None = None,
    ) -> CiSync:
        return await create_sync_row(
            self._store,
            self._sync,
            self._audit,
            repository,
            actor=actor,
            branch=branch,
            commit_sha=commit_sha,
            pr_number=pr_number,
            base_commit=base_commit,
        )

    def enqueue(self, ci_sync: CiSync) -> None:
        start_in_process(self._runner, ci_sync.id)

    async def get_sync(self, actor: ActorContext, sync_id: UUID) -> tuple[CiSync, Repository]:
        policy.require_read(actor)
        ci_sync = await self._store.get_sync(sync_id)
        if ci_sync is None or ci_sync.org_id != actor.org_id:
            raise policy.not_found("Sync")
        repository = await self._store.get_repository(actor.org_id, ci_sync.repository_id)
        if repository is None or (
            actor.project_ids is not None and repository.project_id not in actor.project_ids
        ):
            raise policy.not_found("Sync")
        return ci_sync, repository

    async def list_syncs(
        self, actor: ActorContext, scope: ArchitectureRef, *, cursor: str | None, limit: int | None
    ) -> SyncPage:
        policy.require_read(actor)
        repository = await self._store.binding_for_architecture(scope.org_id, scope.architecture_id)
        if repository is None:
            return SyncPage(data=(), next_cursor=None)
        size = clamp_limit(limit)
        rows = await self._store.list_syncs(scope.org_id, repository.id, after=_after(cursor), limit=size + 1)
        page, more = rows[:size], len(rows) > size
        next_cursor = (
            encode_cursor(page[-1].created_at, public_sync_id(page[-1].id)) if more and page else None
        )
        return SyncPage(data=tuple(page), next_cursor=next_cursor)

    async def open_proposal_pull_request(
        self,
        actor: ActorContext,
        scope: ArchitectureRef,
        *,
        proposal_id: UUID,
        title: str | None = None,
        rationale: str | None = None,
    ) -> PullRequest:
        """Commit a proposal's rendered Terraform on a branch and open a PR a person merges."""
        policy.require_sync(actor)
        repository = await self._store.binding_for_architecture(scope.org_id, scope.architecture_id)
        if repository is None:
            raise policy.not_found("Repository binding")
        if repository.provider is not GitProvider.GITHUB or not repository.installation_ref:
            raise InvalidGitRequestError(
                "Opening a pull request needs a GitHub App binding",
                code=policy.ERROR_NOT_CONFIGURED,
            )
        if self._renderer is None or self._publisher is None:
            raise InvalidGitRequestError(
                "GitHub publishing is not configured on this deployment",
                code=policy.ERROR_NOT_CONFIGURED,
            )
        existing = next(
            (
                item
                for item in await self._store.list_pull_requests(scope.org_id, repository.id)
                if item.proposal_id == proposal_id and item.state is PullRequestState.OPEN
            ),
            None,
        )
        if existing is not None:
            return existing
        files = await self._renderer.render(
            org_id=scope.org_id,
            architecture_id=scope.architecture_id,
            proposal_id=proposal_id,
        )
        if not files:
            raise ConflictError(
                "The proposal does not apply to the current head", code="OCTO_GIT_409_STALE_PROPOSAL"
            )
        prefixed = _under_root(files, repository.root_path)
        proposal_ref = encode(IdPrefix.PROPOSAL, proposal_id)
        branch = f"octopoda/proposal-{proposal_ref.removeprefix('prp_').lower()}"
        body = render_proposal_pr(
            architecture=scope.slug,
            proposal_id=proposal_ref,
            title=title or f"Apply proposal {proposal_ref}",
            rationale=rationale,
            files=list(prefixed),
            links={"Proposal": f"/v1/proposals/{proposal_ref}"},
        )
        result = await self._publisher.open_change_pr(
            repository=repository,
            proposal_id=proposal_id,
            version_id=None,
            branch=branch,
            files=prefixed,
            title=title or f"Octopoda proposal {proposal_ref} ({scope.slug})",
            body=body,
        )
        if not result.opened:
            raise OctopodaError(
                f"GitHub did not open the pull request: {result.reason or 'unknown error'}",
                code=policy.ERROR_GITHUB,
                status_code=502,
            )
        opened = await self._store.list_pull_requests(scope.org_id, repository.id)
        row = next((item for item in opened if item.number == result.number), None)
        await self._audit.record(
            AuditEntry(
                org_id=scope.org_id,
                actor=actor.actor,
                action=AuditAction.GIT_PULL_REQUEST_OPENED,
                subject_type="git_pull_request",
                subject_id=str(result.number),
                project_id=scope.project_id,
                architecture_id=scope.architecture_id,
                detail={
                    "repository": repository.full_name,
                    "branch": result.branch,
                    "proposalId": proposal_ref,
                    "url": result.url,
                },
            )
        )
        if row is None:
            raise ConflictError("The pull request was opened but not recorded", code=policy.ERROR_GITHUB)
        return row

    async def list_pull_requests(
        self, actor: ActorContext, *, limit: int | None = None
    ) -> list[tuple[PullRequest, Repository]]:
        policy.require_read(actor)
        return await self._store.pull_requests_for_org(
            actor.org_id, project_ids=actor.project_ids, limit=clamp_limit(limit)
        )

    async def comment(
        self, actor: ActorContext, sync_id: UUID, *, architecture_slug: str | None = None
    ) -> str:
        ci_sync, repository = await self.get_sync(actor, sync_id)
        report = ci_sync.report or {}
        if report.get("status") not in {"succeeded", "failed"}:
            raise ConflictError("The sync has not finished yet", code="OCTO_GIT_409_NOT_FINISHED")
        links = {"Sync": f"/v1/orgs/{_org_ref(actor)}/git/syncs/{public_sync_id(ci_sync.id)}"}
        proposal = (report.get("import") or {}).get("proposalId")
        if proposal:
            links["Proposal"] = f"/v1/proposals/{proposal}"
        run = (report.get("findings") or {}).get("runId")
        if run:
            links["Scan"] = f"/v1/runs/{run}"
        return render_comment(report, architecture=architecture_slug or repository.full_name, links=links)

    # -- helpers ----------------------------------------------------------------------------------

    def _github_enabled(self) -> bool:
        return self._github is not None and self._install_state is not None and bool(self._app_slug)

    async def _consume_state(self, org_id: UUID, jti: str) -> None:
        stored = await keys.get_response(self._session, org_id=org_id, scope=INSTALL_STATE_SCOPE, key=jti)
        if stored is not None:
            raise InvalidGitRequestError("This install link was already used", code=policy.ERROR_INSTALLATION)
        await keys.store_response(
            self._session,
            org_id=org_id,
            scope=INSTALL_STATE_SCOPE,
            key=jti,
            request_hash=jti,
            response={"used": True},
            status_code=200,
            ttl_hours=1,
        )

    async def _installation_or_404(self, actor: ActorContext, installation_id: UUID) -> Installation:
        installation = await self._store.get_installation(actor.org_id, installation_id)
        if installation is None:
            raise policy.not_found("GitHub installation")
        return installation

    async def _require_installation(
        self, actor: ActorContext, installation: str | None, full_name: str
    ) -> Installation:
        if not installation:
            raise InvalidGitRequestError(
                "Choose a GitHub App installation before binding a repository",
                code=policy.ERROR_INSTALLATION,
            )
        if self._github is None:
            raise InvalidGitRequestError(
                "The GitHub App is not configured on this deployment",
                code=policy.ERROR_NOT_CONFIGURED,
            )
        try:
            installation_id = decode(installation, IdPrefix.GIT_INSTALLATION)
        except ValueError as exc:
            raise policy.not_found("GitHub installation") from exc
        row = await self._installation_or_404(actor, installation_id)
        if not row.active:
            raise InvalidGitRequestError(
                f"The installation on {row.account_login} is {row.status.value}",
                code=policy.ERROR_INSTALLATION,
            )
        visible = {item.full_name for item in await self._github.repositories(row.external_id)}
        if full_name not in visible:
            raise InvalidGitRequestError(
                f"Repository {full_name!r} is not in the scope of this installation",
                details={"installation": row.account_login},
            )
        return row

    async def _github_default_branch(self, installation: Installation, full_name: str) -> str | None:
        assert self._github is not None  # noqa: S101 - checked by the caller
        return await self._github.default_branch(installation.external_id, full_name)

    def setup_error_redirect(self, code: str) -> str | None:
        """Where to send the browser when the install callback fails (None: raise instead)."""
        if not self._setup_redirect_url:
            return None
        separator = "&" if "?" in self._setup_redirect_url else "?"
        return f"{self._setup_redirect_url}{separator}status=error&reason={code}"

    def _redirect(self, *, installation: str, architecture: UUID) -> str | None:
        if not self._setup_redirect_url:
            return None
        separator = "&" if "?" in self._setup_redirect_url else "?"
        return (
            f"{self._setup_redirect_url}{separator}installation={installation}"
            f"&architecture={encode(IdPrefix.ARCHITECTURE, architecture)}"
        )

    async def _record(
        self, actor: ActorContext, scope: ArchitectureRef, action: AuditAction, repository: Repository
    ) -> None:
        await self._audit.record(
            AuditEntry(
                org_id=scope.org_id,
                actor=actor.actor,
                action=action,
                subject_type="repository",
                subject_id=str(repository.id),
                project_id=scope.project_id,
                architecture_id=scope.architecture_id,
                detail={
                    "provider": repository.provider.value,
                    "fullName": repository.full_name,
                    "rootPath": repository.root_path,
                    "rootPaths": list(repository.root_paths),
                    "branches": list(repository.branches),
                    "branch": repository.default_branch,
                },
            )
        )


async def create_sync_row(
    store: GitStore,
    sync: SyncReporter,
    audit: AuditTrail,
    repository: Repository,
    *,
    actor: ActorRef,
    branch: str,
    commit_sha: str,
    pr_number: int | None = None,
    base_commit: str | None = None,
) -> CiSync:
    assert repository.architecture_id is not None  # noqa: S101 - bindings always carry one
    ci_sync = CiSync(
        org_id=repository.org_id,
        repository_id=repository.id,
        commit_sha=commit_sha,
        branch=branch,
        base_commit=base_commit,
        pr_number=pr_number,
        report={
            "status": "queued",
            "requestedBy": actor.model_dump(mode="json", by_alias=True),
        },
    )
    await store.insert_sync(ci_sync)
    await sync.start(
        SyncStart(
            org_id=repository.org_id,
            project_id=repository.project_id,
            component=SyncComponent.GITHUB,
            trigger=f"{repository.provider.value}.pull",
            architecture_id=repository.architecture_id,
            idempotency_key=sync_attempt_key(ci_sync.id),
        )
    )
    await audit.record(
        AuditEntry(
            org_id=repository.org_id,
            actor=actor,
            action=AuditAction.GIT_SYNC_STARTED,
            subject_type="git_sync",
            subject_id=public_sync_id(ci_sync.id),
            project_id=repository.project_id,
            architecture_id=repository.architecture_id,
            detail={
                "repository": repository.full_name,
                "branch": branch,
                "commitSha": commit_sha or None,
                "pullRequest": pr_number,
            },
        )
    )
    return ci_sync


def _in_flight(onboarding: Onboarding) -> bool:
    if onboarding.status == "waiting":  # parked on the person's choices: not lost, just waiting
        return True
    fresh = utcnow() - onboarding.updated_at < ONBOARDING_STALE_AFTER
    return onboarding.status in _ONBOARDING_IN_FLIGHT and fresh


def _under_root(files: dict[str, str], root_path: str) -> dict[str, str]:
    """Rendered paths are module-relative; the repository holds them under its bound root."""
    root = (root_path or ".").strip("/")
    if root in {"", "."}:
        return dict(files)
    return {f"{root}/{path}".lstrip("/"): content for path, content in files.items()}


def _org_ref(actor: ActorContext) -> str:
    return actor.org_slug or encode(IdPrefix.ORGANIZATION, actor.org_id)


def _after(cursor: str | None) -> CursorKey | None:
    if not cursor:
        return None
    try:
        moment, public = decode_cursor(cursor)
        return moment, decode(public, IdPrefix.JOB)
    except ValueError as exc:
        raise InvalidGitRequestError("Malformed cursor") from exc


__all__ = [
    "ArchitectureRef",
    "GitService",
    "InstallCompletion",
    "InstallUrl",
    "InstallationView",
    "InvalidGitRequestError",
    "SyncPage",
    "SyncView",
    "create_sync_row",
]

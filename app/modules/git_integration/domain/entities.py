"""Git integration entities: the GitHub App installation, repository bindings, webhook deliveries
(idempotency), CI syncs, pull requests opened from proposals, and PR comments.

Octopoda never pushes to the default branch (GI-3): a fix or a proposal is a branch and a PR that a
person merges.
"""

from datetime import datetime
from fnmatch import fnmatchcase
from typing import Any
from uuid import UUID

from pydantic import Field, field_validator

from app.modules.git_integration.domain.value_objects import (
    DeliveryStatus,
    GitProvider,
    InstallationStatus,
    PullRequestState,
    Verdict,
)
from app.shared.clock import utcnow
from app.shared.entity import Entity

ROOT_EVERYTHING = "."
#: The folder the platform owns in a repository (two-way sync writes nothing else).
MANAGED_FOLDER = "octopoda"


class Installation(Entity):
    """A GitHub App installation: the org account the App was installed on and its repo scope."""

    org_id: UUID
    provider: GitProvider = GitProvider.GITHUB
    external_id: str  # GitHub's installation id (not a secret)
    account_login: str
    account_type: str = "Organization"  # GitHub: 'User' | 'Organization'
    status: InstallationStatus = InstallationStatus.ACTIVE
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    @property
    def active(self) -> bool:
        return self.status is InstallationStatus.ACTIVE


class Repository(Entity):
    """One architecture bound to one repository root.

    ``root_path`` is the Terraform root (where the plan and the scanners run). ``root_paths`` narrows
    which folders trigger a sync (empty = the root only) and ``branches`` which branches do (empty =
    the default branch). Entries may use ``*``/``?`` globs.
    """

    org_id: UUID
    project_id: UUID
    architecture_id: UUID | None = None  # the sync target (migration 0008)
    provider: GitProvider = GitProvider.GITHUB
    full_name: str  # 'acme/orders-infra'
    root_path: str = ROOT_EVERYTHING
    default_branch: str = "main"
    root_paths: tuple[str, ...] = ()  # watched folders; empty means (root_path,)
    branches: tuple[str, ...] = ()  # watched branches; empty means (default_branch,)
    installation_id: UUID | None = None  # git.installations row (GitHub App)
    installation_ref: str | None = None  # GitHub's installation id, when the App is used
    ci_token_id: UUID | None = None  # identity.api_tokens row used by the action
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    disconnected_at: datetime | None = None
    # --- two-way sync (migration 0018) ---
    #: The folder the platform writes, planned as its own Terraform root. ``None`` → derived.
    managed_path: str | None = None
    auto_push: bool | None = None  # None reads as on
    auto_apply: bool | None = None  # None reads as on
    sync_branch: str | None = None  # None → 'octopoda/sync/<arch8>'
    last_imported_sha: str | None = None
    last_exported_version_id: UUID | None = None
    last_exported_sha: str | None = None
    #: ``ExportBaseline.to_dict()``: what the platform last pushed (the next reconcile's merge base).
    export_baseline: dict[str, Any] | None = None
    #: The same for the open sync PR: it becomes ``export_baseline`` when that PR merges. Never
    #: reconcile the default branch against it (the PR's changes are not there yet).
    pending_baseline: dict[str, Any] | None = None

    @property
    def managed_root(self) -> str:
        if self.managed_path:
            return self.managed_path.strip("/") or MANAGED_FOLDER
        root = self.root_path.strip("/")
        return MANAGED_FOLDER if root in {"", ROOT_EVERYTHING} else f"{root}/{MANAGED_FOLDER}"

    @property
    def pushes(self) -> bool:
        return self.auto_push is not False

    @property
    def applies(self) -> bool:
        return self.auto_apply is not False

    @property
    def rolling_branch(self) -> str:
        if self.sync_branch:
            return self.sync_branch
        suffix = str(self.architecture_id or self.id).replace("-", "")[:8]
        return f"octopoda/sync/{suffix}"

    @field_validator("root_paths", "branches", mode="before")
    @classmethod
    def _none_is_empty(cls, value: object) -> object:
        """A row written before the scope columns existed reads back as an empty scope."""
        return () if value is None else value

    @property
    def watch_roots(self) -> tuple[str, ...]:
        return self.root_paths or (self.root_path,)

    @property
    def watch_branches(self) -> tuple[str, ...]:
        return self.branches or (self.default_branch,)

    def matches_branch(self, branch: str) -> bool:
        return any(fnmatchcase(branch, pattern) for pattern in self.watch_branches)

    def watches_paths(self, paths: list[str]) -> bool:
        """Whether a change to ``paths`` is inside a watched folder (repo-relative paths)."""
        if not paths:
            return True
        roots = [root for root in self.watch_roots if root not in {"", ROOT_EVERYTHING}]
        if not roots:
            return True
        roots.append(self.managed_root)  # edits to the platform's folder are always imported back
        return any(path == root or path.startswith(f"{root}/") for path in paths for root in roots)


class WebhookDelivery(Entity):
    org_id: UUID | None = None  # unknown until the signature/token is resolved
    provider: GitProvider
    delivery_id: str  # provider delivery id / idempotency key
    event: str
    signature_valid: bool
    payload_uri: str | None = None
    status: DeliveryStatus = DeliveryStatus.RECEIVED
    error: dict[str, Any] | None = None
    received_at: datetime = Field(default_factory=utcnow)
    processed_at: datetime | None = None


class CiSync(Entity):
    """One CI run that uploaded a plan for a commit and got a report back (GI-1/GI-2)."""

    org_id: UUID
    repository_id: UUID
    commit_sha: str
    branch: str | None = None
    base_commit: str | None = None
    pr_number: int | None = None
    import_job_id: UUID | None = None
    version_id: UUID | None = None
    report: dict[str, Any] | None = None  # component/cost/findings deltas + sync status
    verdict: Verdict | None = None
    created_at: datetime = Field(default_factory=utcnow)


class PullRequest(Entity):
    """A PR opened by Octopoda for a proposal or a repository fix (GI-3)."""

    org_id: UUID
    repository_id: UUID
    proposal_id: UUID | None = None
    change_set_id: UUID | None = None
    ci_sync_id: UUID | None = None
    number: int | None = None
    url: str | None = None
    branch: str
    base_branch: str = "main"
    state: PullRequestState = PullRequestState.DRAFT
    head_sha: str | None = None
    merge_commit_sha: str | None = None
    version_id: UUID | None = None  # version created on merge (GI-4)
    opened_at: datetime | None = None
    merged_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class SyncLink(Entity):
    """A version ↔ commit link: ``in`` (a commit became the version) or ``out`` (pushed)."""

    org_id: UUID
    architecture_id: UUID
    repository_id: UUID
    version_id: UUID
    commit_sha: str
    direction: str  # 'in' | 'out'
    pr_number: int | None = None
    ci_sync_id: UUID | None = None
    created_at: datetime = Field(default_factory=utcnow)


class Onboarding(Entity):
    """One "connect a repository" run (G2)."""

    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    repository_id: UUID
    status: str = "queued"  # queued | running | waiting | succeeded | failed
    path: str | None = None  # 'import' | 'design'
    inventory: dict[str, Any] | None = None
    ci_sync_id: UUID | None = None
    agent_session_id: UUID | None = None
    agent_run_id: UUID | None = None
    proposal_id: UUID | None = None
    report: dict[str, Any] | None = None
    created_by: dict[str, Any]
    idempotency_key: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class PrComment(Entity):
    org_id: UUID
    repository_id: UUID
    pr_number: int
    ci_sync_id: UUID | None = None
    external_comment_id: str | None = None
    markdown_hash: str
    posted_at: datetime = Field(default_factory=utcnow)


__all__ = [
    "MANAGED_FOLDER",
    "ROOT_EVERYTHING",
    "CiSync",
    "Installation",
    "Onboarding",
    "PrComment",
    "PullRequest",
    "Repository",
    "SyncLink",
    "WebhookDelivery",
]

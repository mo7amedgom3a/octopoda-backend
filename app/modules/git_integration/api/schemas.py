"""Git integration API schemas (camelCase, public ids)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.core.ids import IdPrefix, encode
from app.modules.git_integration.application.runner import public_sync_id
from app.modules.git_integration.application.services import InstallationView, SyncView
from app.modules.git_integration.domain.entities import CiSync, Onboarding, PullRequest, Repository
from app.modules.git_integration.ports.outbound import GitHubRepository


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class ApiInput(ApiModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class ConnectIn(ApiInput):
    provider: str = Field(default="mock", max_length=16, description="mock (fixtures) or github")
    full_name: str = Field(min_length=3, max_length=200, pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    installation: str | None = Field(
        default=None, max_length=64, description="git_… installation id (github)"
    )
    branch: str = Field(default="main", min_length=1, max_length=200, description="default branch")
    root_path: str = Field(default=".", max_length=500, description="the Terraform root")
    root_paths: list[str] = Field(
        default_factory=list, max_length=20, description="folders whose changes trigger a sync"
    )
    branches: list[str] = Field(
        default_factory=list, max_length=20, description="watched branch patterns ('*' allowed)"
    )


class StartSyncIn(ApiInput):
    branch: str | None = Field(default=None, max_length=200)


class InstallUrlOut(ApiModel):
    url: str
    expires_at: datetime


class RepositoryOut(ApiModel):
    provider: str
    full_name: str
    branch: str
    root_path: str
    root_paths: list[str]
    branches: list[str]
    installation: str | None
    architecture_id: str | None
    connected_at: datetime
    managed_path: str = Field(description="the folder the platform writes (planned as its own root)")
    auto_push: bool = Field(description="applied versions open/update the rolling sync PR")
    auto_apply: bool = Field(description="clean merged repository changes are applied without review")
    sync_branch: str

    @classmethod
    def of(cls, repository: Repository) -> RepositoryOut:
        return cls(
            provider=repository.provider.value,
            full_name=repository.full_name,
            branch=repository.default_branch,
            root_path=repository.root_path,
            root_paths=[root for root in repository.watch_roots],
            branches=[branch for branch in repository.watch_branches],
            installation=(
                encode(IdPrefix.GIT_INSTALLATION, repository.installation_id)
                if repository.installation_id
                else None
            ),
            architecture_id=(
                encode(IdPrefix.ARCHITECTURE, repository.architecture_id)
                if repository.architecture_id
                else None
            ),
            connected_at=repository.updated_at,
            managed_path=repository.managed_root,
            auto_push=repository.pushes,
            auto_apply=repository.applies,
            sync_branch=repository.rolling_branch,
        )


class InstallationOut(ApiModel):
    id: str
    provider: str
    account: str
    account_type: str
    status: str
    bound_repositories: int
    created_at: datetime

    @classmethod
    def of(cls, view: InstallationView) -> InstallationOut:
        installation = view.installation
        return cls(
            id=encode(IdPrefix.GIT_INSTALLATION, installation.id),
            provider=installation.provider.value,
            account=installation.account_login,
            account_type=installation.account_type,
            status=installation.status.value,
            bound_repositories=view.bound_repositories,
            created_at=installation.created_at,
        )


class InstallationListOut(ApiModel):
    data: list[InstallationOut]


class InstallableRepositoryOut(ApiModel):
    full_name: str
    private: bool
    default_branch: str
    pushed_at: str | None

    @classmethod
    def of(cls, repository: GitHubRepository) -> InstallableRepositoryOut:
        return cls(
            full_name=repository.full_name,
            private=repository.private,
            default_branch=repository.default_branch,
            pushed_at=repository.pushed_at,
        )


class InstallableRepositoryListOut(ApiModel):
    data: list[InstallableRepositoryOut]


class SyncOut(ApiModel):
    id: str
    status: str
    verdict: str | None
    repository: str
    branch: str | None
    commit_sha: str | None
    pull_request: int | None
    created_at: datetime
    report: dict[str, Any]

    @classmethod
    def of(cls, ci_sync: CiSync, repository: Repository) -> SyncOut:
        report = {key: value for key, value in (ci_sync.report or {}).items() if key != "requestedBy"}
        return cls(
            id=public_sync_id(ci_sync.id),
            status=str(report.get("status", "queued")),
            verdict=ci_sync.verdict.value if ci_sync.verdict else None,
            repository=repository.full_name,
            branch=ci_sync.branch,
            commit_sha=ci_sync.commit_sha or None,
            pull_request=ci_sync.pr_number,
            created_at=ci_sync.created_at,
            report=report,
        )


class SyncPageOut(ApiModel):
    data: list[SyncOut]
    next_cursor: str | None


class CommentOut(ApiModel):
    markdown: str


class RangeCommentOut(ApiModel):
    """The PR comment between two versions plus the structured report it was rendered from."""

    markdown: str
    report: dict[str, Any]


class SourcesOut(ApiModel):
    providers: dict[str, list[str]]
    github_configured: bool = False


class PullRequestOut(ApiModel):
    id: str
    repository: str
    number: int | None
    url: str | None
    branch: str
    base_branch: str
    state: str
    head_sha: str | None
    merge_commit_sha: str | None
    version_id: str | None
    sync_id: str | None
    opened_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, pull: PullRequest, repository: Repository) -> PullRequestOut:
        return cls(
            id=encode(IdPrefix.PULL_REQUEST, pull.id),
            repository=repository.full_name,
            number=pull.number,
            url=pull.url,
            branch=pull.branch,
            base_branch=pull.base_branch,
            state=pull.state.value,
            head_sha=pull.head_sha,
            merge_commit_sha=pull.merge_commit_sha,
            version_id=encode(IdPrefix.VERSION, pull.version_id) if pull.version_id else None,
            sync_id=public_sync_id(pull.ci_sync_id) if pull.ci_sync_id else None,
            opened_at=pull.opened_at or pull.created_at,
            updated_at=pull.updated_at,
        )


class PullRequestListOut(ApiModel):
    data: list[PullRequestOut]


class OpenPullRequestIn(ApiInput):
    """Optional overrides for the pull request the proposal becomes."""

    title: str | None = Field(default=None, max_length=200)
    rationale: str | None = Field(default=None, max_length=5000)


class OpenPullRequestOut(ApiModel):
    number: int | None
    url: str | None
    branch: str
    base_branch: str
    state: str

    @classmethod
    def of(cls, pull: PullRequest) -> OpenPullRequestOut:
        return cls(
            number=pull.number,
            url=pull.url,
            branch=pull.branch,
            base_branch=pull.base_branch,
            state=pull.state.value,
        )


# --- two-way sync ----------------------------------------------------------------------------------


class SyncSettingsIn(ApiInput):
    auto_push: bool | None = None
    auto_apply: bool | None = None
    managed_path: str | None = Field(default=None, min_length=1, max_length=500)


class VersionRefOut(ApiModel):
    version_id: str
    seq: int | None = None


class SyncPullRequestOut(ApiModel):
    number: int | None
    url: str | None
    branch: str
    state: str


class SyncStateOut(ApiModel):
    state: str = Field(description="in_sync | platform_ahead | git_ahead | diverged | unlinked")
    platform_ahead: bool
    git_ahead: bool
    conflict: bool
    head: VersionRefOut | None
    last_exported: VersionRefOut | None
    last_exported_sha: str | None
    last_imported_sha: str | None
    branch_sha: str | None
    sync_pull_request: SyncPullRequestOut | None
    auto_apply: dict[str, Any] | None = Field(
        default=None,
        description="the last default-branch sync: applied | held | conflict (+ reason, proposal)",
    )
    repository: RepositoryOut

    @classmethod
    def of(cls, view: SyncView) -> SyncStateOut:
        repository, state, pull = view.repository, view.state, view.sync_pr
        return cls(
            state=state.state,
            platform_ahead=state.platform_ahead,
            git_ahead=state.git_ahead,
            conflict=state.conflict,
            head=(
                VersionRefOut(version_id=encode(IdPrefix.VERSION, state.head_version_id), seq=state.head_seq)
                if state.head_version_id
                else None
            ),
            last_exported=(
                VersionRefOut(
                    version_id=encode(IdPrefix.VERSION, repository.last_exported_version_id),
                    # Known without a lookup when git holds the head (the usual, in-sync case).
                    seq=(
                        state.head_seq
                        if repository.last_exported_version_id == state.head_version_id
                        else None
                    ),
                )
                if repository.last_exported_version_id
                else None
            ),
            last_exported_sha=repository.last_exported_sha,
            last_imported_sha=repository.last_imported_sha,
            branch_sha=state.branch_sha,
            sync_pull_request=(
                SyncPullRequestOut(
                    number=pull.number, url=pull.url, branch=pull.branch, state=pull.state.value
                )
                if pull is not None
                else None
            ),
            auto_apply=view.auto_apply,
            repository=RepositoryOut.of(repository),
        )


class ExportAcceptedOut(ApiModel):
    status: str = "queued"
    architecture_id: str


class OnboardingOut(ApiModel):
    """One repository onboarding: detect → import or design → assess → report."""

    id: str
    architecture_id: str
    status: str = Field(description="queued | running | waiting | succeeded | failed")
    path: str | None = Field(
        default=None, description="import (Terraform at the bound root) | design (designed from the repo)"
    )
    inventory: dict[str, Any] | None = Field(
        default=None, description="stacks found (type, root, files, importable) and the app profile"
    )
    sync_id: str | None = None
    agent_session_id: str | None = Field(default=None, description="the design run's session (choices)")
    agent_run_id: str | None = None
    proposal_id: str | None = None
    report: dict[str, Any] = Field(
        default_factory=dict,
        description="steps, repository, sync, design, assessment, otherIac, notes, error",
    )
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, onboarding: Onboarding) -> OnboardingOut:
        report = {k: v for k, v in (onboarding.report or {}).items() if k not in {"architecture"}}
        return cls(
            id=encode(IdPrefix.ONBOARDING, onboarding.id),
            architecture_id=encode(IdPrefix.ARCHITECTURE, onboarding.architecture_id),
            status=onboarding.status,
            path=onboarding.path,
            inventory=onboarding.inventory,
            sync_id=public_sync_id(onboarding.ci_sync_id) if onboarding.ci_sync_id else None,
            agent_session_id=(
                encode(IdPrefix.SESSION, onboarding.agent_session_id) if onboarding.agent_session_id else None
            ),
            agent_run_id=(
                encode(IdPrefix.AGENT_RUN, onboarding.agent_run_id) if onboarding.agent_run_id else None
            ),
            proposal_id=encode(IdPrefix.PROPOSAL, onboarding.proposal_id) if onboarding.proposal_id else None,
            report=report,
            created_at=onboarding.created_at,
            updated_at=onboarding.updated_at,
        )

"""Post the sync report as one pull-request comment, updated in place.

Idempotent by content: the rendered markdown's hash is stored per (repository, PR). A re-run with the
same report makes no GitHub call; a re-run with a different report updates the same comment. A GitHub
failure is returned as a reason, never raised: a sync result must stay visible even when the comment
cannot be published.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from uuid import UUID

from app.core.logging import get_logger
from app.modules.git_integration.domain.entities import PrComment, PullRequest, Repository
from app.modules.git_integration.domain.repositories import GitStore
from app.modules.git_integration.domain.value_objects import GitProvider, PullRequestState
from app.modules.git_integration.ports.outbound import (
    CommentResult,
    FixPullRequestResult,
    GitHubWrite,
    PullRequestRef,
)
from app.shared.clock import utcnow

log = get_logger(__name__)


@dataclass(slots=True)
class GitHubPrPublisher:
    store: GitStore
    github: GitHubWrite

    async def comment(
        self, *, repository: Repository, pr_number: int, markdown: str, ci_sync_id: UUID
    ) -> CommentResult:
        if repository.provider is not GitProvider.GITHUB or not repository.installation_ref:
            return CommentResult(skipped=True, reason="the binding has no GitHub installation")
        if not markdown.strip():
            return CommentResult(skipped=True, reason="the report rendered empty")
        digest = hashlib.sha256(markdown.encode()).hexdigest()
        existing = await self.store.comment_for(repository.id, pr_number)
        if existing is not None and existing.markdown_hash == digest and existing.external_comment_id:
            return CommentResult(skipped=True, url=None)
        try:
            if existing is not None and existing.external_comment_id:
                ref = await self.github.update_comment(
                    installation=repository.installation_ref,
                    full_name=repository.full_name,
                    comment_id=existing.external_comment_id,
                    body=markdown,
                )
                updated = True
            else:
                ref = await self.github.create_comment(
                    installation=repository.installation_ref,
                    full_name=repository.full_name,
                    number=pr_number,
                    body=markdown,
                )
                updated = False
        except Exception as exc:  # noqa: BLE001 - the comment is a note on the sync, not the sync
            log.warning(
                "git.pr_comment.failed",
                repository=repository.full_name,
                pull_request=pr_number,
                error=type(exc).__name__,
            )
            return CommentResult(reason=f"{type(exc).__name__}: {exc}"[:300])
        now = utcnow()
        if existing is None:
            await self.store.insert_comment(
                PrComment(
                    org_id=repository.org_id,
                    repository_id=repository.id,
                    pr_number=pr_number,
                    ci_sync_id=ci_sync_id,
                    external_comment_id=ref.id,
                    markdown_hash=digest,
                    posted_at=now,
                )
            )
        else:
            existing.ci_sync_id = ci_sync_id
            existing.external_comment_id = ref.id
            existing.markdown_hash = digest
            existing.posted_at = now
            await self.store.update_comment(existing)
        return CommentResult(posted=not updated, updated=updated, url=ref.url)

    async def open_fix_pr(
        self,
        *,
        repository: Repository,
        ci_sync_id: UUID,
        base_sha: str,
        branch: str,
        files: dict[str, str],
        title: str,
        body: str,
    ) -> FixPullRequestResult:
        if repository.provider is not GitProvider.GITHUB or not repository.installation_ref:
            return FixPullRequestResult(skipped=True, reason="the binding has no GitHub installation")
        if not files:
            return FixPullRequestResult(skipped=True, reason="nothing to propose")
        if not base_sha:
            return FixPullRequestResult(skipped=True, reason="the base commit is unknown")
        try:
            commit_sha = await self.github.commit_files(
                installation=repository.installation_ref,
                full_name=repository.full_name,
                base_sha=base_sha,
                branch=branch,
                files=files,
                message=f"Octopoda: fix the Terraform so it plans ({branch})",
            )
            ref = await self.github.open_pull_request(
                installation=repository.installation_ref,
                full_name=repository.full_name,
                head=branch,
                base=repository.default_branch,
                title=title,
                body=body,
            )
        except Exception as exc:  # noqa: BLE001 - the fix PR is a note on the sync, not the sync
            log.warning(
                "git.fix_pr.failed",
                repository=repository.full_name,
                branch=branch,
                error=type(exc).__name__,
            )
            return FixPullRequestResult(reason=f"{type(exc).__name__}: {exc}"[:300])
        await self._track(repository, ci_sync_id, ref, branch, commit_sha)
        return FixPullRequestResult(opened=True, number=ref.number, url=ref.url, branch=branch)

    async def open_change_pr(
        self,
        *,
        repository: Repository,
        proposal_id: UUID,
        version_id: UUID | None,
        branch: str,
        files: dict[str, str],
        title: str,
        body: str,
    ) -> FixPullRequestResult:
        if repository.provider is not GitProvider.GITHUB or not repository.installation_ref:
            return FixPullRequestResult(skipped=True, reason="the binding has no GitHub installation")
        if not files:
            return FixPullRequestResult(skipped=True, reason="the proposal rendered no files")
        try:
            base_sha = await self.github.head_sha(
                installation=repository.installation_ref,
                full_name=repository.full_name,
                branch=repository.default_branch,
            )
            if not base_sha:
                return FixPullRequestResult(
                    skipped=True,
                    reason=f"the default branch {repository.default_branch!r} has no commit",
                )
            commit_sha = await self.github.commit_files(
                installation=repository.installation_ref,
                full_name=repository.full_name,
                base_sha=base_sha,
                branch=branch,
                files=files,
                message=f"Octopoda: apply proposal {proposal_id}",
            )
            ref = await self.github.open_pull_request(
                installation=repository.installation_ref,
                full_name=repository.full_name,
                head=branch,
                base=repository.default_branch,
                title=title,
                body=body,
            )
        except Exception as exc:  # noqa: BLE001 - a PR failure is a result, not a crash
            log.warning(
                "git.change_pr.failed",
                repository=repository.full_name,
                proposal=str(proposal_id),
                error=type(exc).__name__,
            )
            return FixPullRequestResult(reason=f"{type(exc).__name__}: {exc}"[:300])
        await self._track(
            repository, None, ref, branch, commit_sha, proposal_id=proposal_id, version_id=version_id
        )
        return FixPullRequestResult(opened=True, number=ref.number, url=ref.url, branch=branch)

    async def _track(
        self,
        repository: Repository,
        ci_sync_id: UUID | None,
        ref: PullRequestRef,
        branch: str,
        head_sha: str,
        *,
        proposal_id: UUID | None = None,
        version_id: UUID | None = None,
    ) -> None:
        existing = await self.store.find_pull_request(repository.org_id, repository.id, ref.number)
        now = utcnow()
        if existing is None:
            await self.store.insert_pull_request(
                PullRequest(
                    org_id=repository.org_id,
                    repository_id=repository.id,
                    ci_sync_id=ci_sync_id,
                    proposal_id=proposal_id,
                    version_id=version_id,
                    number=ref.number,
                    url=ref.url,
                    branch=branch,
                    base_branch=repository.default_branch,
                    state=PullRequestState.OPEN,
                    head_sha=ref.head_sha or head_sha,
                    opened_at=now,
                )
            )
            return
        existing.state = PullRequestState.OPEN
        existing.url = ref.url or existing.url
        existing.head_sha = ref.head_sha or head_sha or existing.head_sha
        existing.ci_sync_id = ci_sync_id or existing.ci_sync_id
        existing.proposal_id = proposal_id or existing.proposal_id
        existing.version_id = version_id or existing.version_id
        existing.updated_at = now
        await self.store.update_pull_request(existing)


class NoopPublisher:
    """Skipped when the deployment has no GitHub App (mock bindings, local demos)."""

    async def comment(
        self, *, repository: Repository, pr_number: int, markdown: str, ci_sync_id: UUID
    ) -> CommentResult:
        return CommentResult(skipped=True, reason="GitHub publishing is not configured")

    async def open_fix_pr(
        self,
        *,
        repository: Repository,
        ci_sync_id: UUID,
        base_sha: str,
        branch: str,
        files: dict[str, str],
        title: str,
        body: str,
    ) -> FixPullRequestResult:
        return FixPullRequestResult(skipped=True, reason="GitHub publishing is not configured")

    async def open_change_pr(
        self,
        *,
        repository: Repository,
        proposal_id: UUID,
        version_id: UUID | None,
        branch: str,
        files: dict[str, str],
        title: str,
        body: str,
    ) -> FixPullRequestResult:
        return FixPullRequestResult(skipped=True, reason="GitHub publishing is not configured")


__all__ = ["GitHubPrPublisher", "NoopPublisher"]

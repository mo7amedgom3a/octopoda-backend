"""Git integration entities: repository bindings, webhook deliveries (idempotency), CI syncs,
pull requests opened from proposals, and PR comments. Octopoda never pushes to main (GI-3)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import Field

from app.modules.git_integration.domain.value_objects import (
    DeliveryStatus,
    GitProvider,
    PullRequestState,
    Verdict,
)
from app.shared.clock import utcnow
from app.shared.entity import Entity


class Repository(Entity):
    org_id: UUID
    project_id: UUID
    architecture_id: UUID | None = None  # the sync target (migration 0008)
    provider: GitProvider = GitProvider.GITHUB
    full_name: str  # 'acme/orders-infra'
    root_path: str = "."
    default_branch: str = "main"
    installation_ref: str | None = None  # GitHub App installation, if used
    ci_token_id: UUID | None = None  # identity.api_tokens row used by the action
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    disconnected_at: datetime | None = None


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
    """A PR opened by the customer's action for an Octopoda proposal (GI-3)."""

    org_id: UUID
    repository_id: UUID
    proposal_id: UUID | None = None
    change_set_id: UUID | None = None
    number: int | None = None
    url: str | None = None
    branch: str
    state: PullRequestState = PullRequestState.DRAFT
    head_sha: str | None = None
    merge_commit_sha: str | None = None
    version_id: UUID | None = None  # version created on merge (GI-4)
    opened_at: datetime | None = None
    merged_at: datetime | None = None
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

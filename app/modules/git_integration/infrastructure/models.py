"""Git integration tables (Postgres schema ``git``)."""

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mixins import CreatedAtMixin, IdMixin, TenantMixin, TimestampsMixin
from app.core.db.types import JSONB, index, str_enum
from app.modules.git_integration.domain.value_objects import (
    DeliveryStatus,
    GitProvider,
    InstallationStatus,
    PullRequestState,
    Verdict,
)

SCHEMA = "git"


class InstallationRow(IdMixin, TenantMixin, TimestampsMixin, Base):
    """The GitHub App installation an org authorised (the repository scope it picked)."""

    __tablename__ = "installations"
    __table_args__ = (
        index("installations", "provider", "external_id", unique=True),
        index("installations", "org_id", "status"),
        {"schema": SCHEMA},
    )

    provider: Mapped[GitProvider] = mapped_column(str_enum(GitProvider))
    external_id: Mapped[str] = mapped_column(sa.String(64))
    account_login: Mapped[str] = mapped_column(sa.Text())
    account_type: Mapped[str] = mapped_column(sa.String(32))
    status: Mapped[InstallationStatus] = mapped_column(str_enum(InstallationStatus))


class RepositoryRow(IdMixin, TenantMixin, TimestampsMixin, Base):
    __tablename__ = "repositories"
    __table_args__ = (
        index("repositories", "project_id", "provider", "full_name", "root_path", unique=True),
        index("repositories", "org_id", "project_id"),
        index("repositories", "org_id", "architecture_id"),
        index("repositories", "org_id", "full_name"),
        {"schema": SCHEMA},
    )

    project_id: Mapped[UUID] = mapped_column(sa.Uuid())
    architecture_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    provider: Mapped[GitProvider] = mapped_column(str_enum(GitProvider))
    full_name: Mapped[str] = mapped_column(sa.Text())
    root_path: Mapped[str] = mapped_column(sa.Text())
    root_paths: Mapped[list[str] | None] = mapped_column(JSONB)
    branches: Mapped[list[str] | None] = mapped_column(JSONB)
    default_branch: Mapped[str] = mapped_column(sa.Text())
    installation_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    installation_ref: Mapped[str | None] = mapped_column(sa.Text())
    ci_token_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    disconnected_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    # two-way sync (migration 0018)
    managed_path: Mapped[str | None] = mapped_column(sa.Text())
    auto_push: Mapped[bool | None] = mapped_column(sa.Boolean())
    auto_apply: Mapped[bool | None] = mapped_column(sa.Boolean())
    sync_branch: Mapped[str | None] = mapped_column(sa.Text())
    last_imported_sha: Mapped[str | None] = mapped_column(sa.String(64))
    last_exported_version_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    last_exported_sha: Mapped[str | None] = mapped_column(sa.String(64))
    export_baseline: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    pending_baseline: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class WebhookDeliveryRow(IdMixin, Base):
    """``org_id`` is nullable until the delivery is authenticated; indexed for tenant queries."""

    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        index("webhook_deliveries", "provider", "delivery_id", unique=True),
        index("webhook_deliveries", "org_id", "received_at"),
        {"schema": SCHEMA},
    )

    org_id: Mapped[UUID | None] = mapped_column(sa.Uuid(), sort_order=-90)
    provider: Mapped[GitProvider] = mapped_column(str_enum(GitProvider))
    delivery_id: Mapped[str] = mapped_column(sa.String(128))
    event: Mapped[str] = mapped_column(sa.String(64))
    signature_valid: Mapped[bool] = mapped_column(sa.Boolean())
    payload_uri: Mapped[str | None] = mapped_column(sa.Text())
    status: Mapped[DeliveryStatus] = mapped_column(str_enum(DeliveryStatus))
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    received_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    processed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class CiSyncRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "ci_syncs"
    __table_args__ = (
        index("ci_syncs", "org_id", "repository_id", "created_at"),
        index("ci_syncs", "repository_id", "commit_sha"),
        {"schema": SCHEMA},
    )

    repository_id: Mapped[UUID] = mapped_column(sa.Uuid())
    commit_sha: Mapped[str] = mapped_column(sa.String(64))
    branch: Mapped[str | None] = mapped_column(sa.Text())
    base_commit: Mapped[str | None] = mapped_column(sa.String(64))
    pr_number: Mapped[int | None] = mapped_column(sa.Integer())
    import_job_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    version_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    report: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    verdict: Mapped[Verdict | None] = mapped_column(str_enum(Verdict))


class PullRequestRow(IdMixin, TenantMixin, TimestampsMixin, Base):
    __tablename__ = "pull_requests"
    __table_args__ = (
        index("pull_requests", "org_id", "repository_id", "state"),
        index("pull_requests", "proposal_id"),
        index("pull_requests", "repository_id", "number", unique=True),
        index("pull_requests", "ci_sync_id"),
        {"schema": SCHEMA},
    )

    repository_id: Mapped[UUID] = mapped_column(sa.Uuid())
    proposal_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    change_set_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    ci_sync_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    number: Mapped[int | None] = mapped_column(sa.Integer())
    url: Mapped[str | None] = mapped_column(sa.Text())
    branch: Mapped[str] = mapped_column(sa.Text())
    base_branch: Mapped[str] = mapped_column(sa.Text())
    state: Mapped[PullRequestState] = mapped_column(str_enum(PullRequestState))
    head_sha: Mapped[str | None] = mapped_column(sa.String(64))
    merge_commit_sha: Mapped[str | None] = mapped_column(sa.String(64))
    version_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    opened_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    merged_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class PrCommentRow(IdMixin, TenantMixin, Base):
    __tablename__ = "pr_comments"
    __table_args__ = (
        index("pr_comments", "org_id", "repository_id", "pr_number"),
        index("pr_comments", "repository_id", "pr_number", unique=True),
        {"schema": SCHEMA},
    )

    repository_id: Mapped[UUID] = mapped_column(sa.Uuid())
    pr_number: Mapped[int] = mapped_column(sa.Integer())
    ci_sync_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    external_comment_id: Mapped[str | None] = mapped_column(sa.String(64))
    markdown_hash: Mapped[str] = mapped_column(sa.String(64))
    posted_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class SyncLinkRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    """The version ↔ commit ledger: one row per direction (``in`` / ``out``)."""

    __tablename__ = "sync_links"
    __table_args__ = (
        index("sync_links", "architecture_id", "version_id", "direction", unique=True),
        index("sync_links", "org_id", "architecture_id", "created_at"),
        index("sync_links", "repository_id", "commit_sha"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    repository_id: Mapped[UUID] = mapped_column(sa.Uuid())
    version_id: Mapped[UUID] = mapped_column(sa.Uuid())
    commit_sha: Mapped[str] = mapped_column(sa.String(64))
    direction: Mapped[str] = mapped_column(sa.String(8))
    pr_number: Mapped[int | None] = mapped_column(sa.Integer())
    ci_sync_id: Mapped[UUID | None] = mapped_column(sa.Uuid())


class OnboardingRow(IdMixin, TenantMixin, TimestampsMixin, Base):
    """One "connect a repository" run: inventory → import or design → assessment."""

    __tablename__ = "onboardings"
    __table_args__ = (
        index("onboardings", "org_id", "architecture_id", "created_at"),
        index("onboardings", "org_id", "idempotency_key", unique=True),
        {"schema": SCHEMA},
    )

    project_id: Mapped[UUID] = mapped_column(sa.Uuid())
    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    repository_id: Mapped[UUID] = mapped_column(sa.Uuid())
    status: Mapped[str] = mapped_column(sa.String(16))
    path: Mapped[str | None] = mapped_column(sa.String(16))
    inventory: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    ci_sync_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    agent_session_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    agent_run_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    proposal_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    report: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_by: Mapped[dict[str, Any]] = mapped_column(JSONB)
    idempotency_key: Mapped[str | None] = mapped_column(sa.String(128))

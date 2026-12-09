"""git: two-way sync (platform ↔ repository) and repository onboarding.

- ``git.repositories`` gains the binding's sync settings and cursor: the managed folder the
  platform writes (``managed_path``, planned as its own root), ``auto_push`` / ``auto_apply``,
  the rolling ``sync_branch``, the last imported commit, the last exported version and commit,
  and ``export_baseline`` — what the platform last pushed (rendered address → component, glue
  addresses, pushed values) *and merged*, the merge base of the next reconcile; and
  ``pending_baseline``, the same for the open sync PR (it becomes the merge base on merge).
- ``git.sync_links`` — the version ↔ commit ledger, one row per direction
  (``in``: a commit became a version; ``out``: a version was pushed as a commit).
- ``git.onboardings`` — one row per "connect a repository" run: what the repository holds
  (inventory), the path taken (import or design), the sync, the agent run, the proposal and the
  assessment report.

No defaults or CHECKs (module rule): ``auto_push``/``auto_apply`` read ``NULL`` as on.

Revision ID: 0018_git_bidirectional
Revises: 0017_terraform_plans
Create Date: 2026-12-08 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018_git_bidirectional"
down_revision: str | None = "0017_terraform_plans"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB(none_as_null=True, astext_type=sa.Text())


def upgrade() -> None:
    for column in (
        sa.Column("managed_path", sa.Text(), nullable=True),
        sa.Column("auto_push", sa.Boolean(), nullable=True),
        sa.Column("auto_apply", sa.Boolean(), nullable=True),
        sa.Column("sync_branch", sa.Text(), nullable=True),
        sa.Column("last_imported_sha", sa.String(length=64), nullable=True),
        sa.Column("last_exported_version_id", sa.Uuid(), nullable=True),
        sa.Column("last_exported_sha", sa.String(length=64), nullable=True),
        sa.Column("export_baseline", JSONB, nullable=True),
        sa.Column("pending_baseline", JSONB, nullable=True),
    ):
        op.add_column("repositories", column, schema="git")

    op.create_table(
        "sync_links",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("architecture_id", sa.Uuid(), nullable=False),
        sa.Column("repository_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("commit_sha", sa.String(length=64), nullable=False),
        sa.Column("direction", sa.String(length=8), nullable=False),
        sa.Column("pr_number", sa.Integer(), nullable=True),
        sa.Column("ci_sync_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        schema="git",
    )
    op.create_index(
        "uq_sync_links_architecture_id_version_id_direction",
        "sync_links",
        ["architecture_id", "version_id", "direction"],
        unique=True,
        schema="git",
    )
    op.create_index(
        "ix_sync_links_org_id_architecture_id_created_at",
        "sync_links",
        ["org_id", "architecture_id", "created_at"],
        schema="git",
    )
    op.create_index(
        "ix_sync_links_repository_id_commit_sha", "sync_links", ["repository_id", "commit_sha"], schema="git"
    )

    op.create_table(
        "onboardings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("architecture_id", sa.Uuid(), nullable=False),
        sa.Column("repository_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("path", sa.String(length=16), nullable=True),
        sa.Column("inventory", JSONB, nullable=True),
        sa.Column("ci_sync_id", sa.Uuid(), nullable=True),
        sa.Column("agent_session_id", sa.Uuid(), nullable=True),
        sa.Column("agent_run_id", sa.Uuid(), nullable=True),
        sa.Column("proposal_id", sa.Uuid(), nullable=True),
        sa.Column("report", JSONB, nullable=True),
        sa.Column("created_by", JSONB, nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        schema="git",
    )
    op.create_index(
        "ix_onboardings_org_id_architecture_id_created_at",
        "onboardings",
        ["org_id", "architecture_id", "created_at"],
        schema="git",
    )
    op.create_index(
        "uq_onboardings_org_id_idempotency_key",
        "onboardings",
        ["org_id", "idempotency_key"],
        unique=True,
        schema="git",
    )


def downgrade() -> None:
    op.drop_index("uq_onboardings_org_id_idempotency_key", table_name="onboardings", schema="git")
    op.drop_index("ix_onboardings_org_id_architecture_id_created_at", table_name="onboardings", schema="git")
    op.drop_table("onboardings", schema="git")
    op.drop_index("ix_sync_links_repository_id_commit_sha", table_name="sync_links", schema="git")
    op.drop_index("ix_sync_links_org_id_architecture_id_created_at", table_name="sync_links", schema="git")
    op.drop_index("uq_sync_links_architecture_id_version_id_direction", table_name="sync_links", schema="git")
    op.drop_table("sync_links", schema="git")
    for name in (
        "pending_baseline",
        "export_baseline",
        "last_exported_sha",
        "last_exported_version_id",
        "last_imported_sha",
        "sync_branch",
        "auto_apply",
        "auto_push",
        "managed_path",
    ):
        op.drop_column("repositories", name, schema="git")

"""git integration phase 2: GitHub App installations, repository scope, one comment/PR per number.

- ``git.installations`` — the App installation an org authorised (the repository scope it picked).
- ``git.repositories`` gains the installation link and the watched scope: ``root_paths`` (folders
  whose changes trigger a sync) and ``branches`` (patterns). Existing rows are backfilled with their
  current root and default branch, so phase-1 bindings keep behaving exactly as before.
- ``git.pr_comments`` and ``git.pull_requests`` gain unique (repository, number) indexes: one
  Octopoda comment and one row per pull request, which is what makes posting idempotent.
- ``git.pull_requests`` also remembers the sync that opened it and the base branch.

Revision ID: 0015_git_github_app
Revises: 0014_workspace_architecture
Create Date: 2026-12-05 00:10:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0015_git_github_app"
down_revision: str | None = "0014_workspace_architecture"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "installations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("external_id", sa.String(length=64), nullable=False),
        sa.Column("account_login", sa.Text(), nullable=False),
        sa.Column("account_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        schema="git",
    )
    op.create_index(
        "uq_installations_provider_external_id",
        "installations",
        ["provider", "external_id"],
        unique=True,
        schema="git",
    )
    op.create_index("ix_installations_org_id_status", "installations", ["org_id", "status"], schema="git")

    op.add_column("repositories", sa.Column("installation_id", sa.Uuid(), nullable=True), schema="git")
    op.add_column("repositories", sa.Column("root_paths", postgresql.JSONB(), nullable=True), schema="git")
    op.add_column("repositories", sa.Column("branches", postgresql.JSONB(), nullable=True), schema="git")
    op.execute(
        "UPDATE git.repositories SET root_paths = json_build_array(root_path)::jsonb WHERE root_paths IS NULL"
    )
    op.execute(
        "UPDATE git.repositories SET branches = json_build_array(default_branch)::jsonb "
        "WHERE branches IS NULL"
    )
    op.create_index("ix_repositories_org_id_full_name", "repositories", ["org_id", "full_name"], schema="git")

    op.add_column("pull_requests", sa.Column("ci_sync_id", sa.Uuid(), nullable=True), schema="git")
    op.add_column("pull_requests", sa.Column("base_branch", sa.Text(), nullable=True), schema="git")
    op.execute("UPDATE git.pull_requests SET base_branch = 'main' WHERE base_branch IS NULL")
    op.alter_column("pull_requests", "base_branch", nullable=False, schema="git")
    op.create_index("ix_pull_requests_ci_sync_id", "pull_requests", ["ci_sync_id"], schema="git")
    op.drop_index("ix_pull_requests_repository_id_number", table_name="pull_requests", schema="git")
    op.create_index(
        "uq_pull_requests_repository_id_number",
        "pull_requests",
        ["repository_id", "number"],
        unique=True,
        schema="git",
    )

    op.create_index(
        "uq_pr_comments_repository_id_pr_number",
        "pr_comments",
        ["repository_id", "pr_number"],
        unique=True,
        schema="git",
    )


def downgrade() -> None:
    op.drop_index("uq_pr_comments_repository_id_pr_number", table_name="pr_comments", schema="git")
    op.drop_index("uq_pull_requests_repository_id_number", table_name="pull_requests", schema="git")
    op.create_index(
        "ix_pull_requests_repository_id_number",
        "pull_requests",
        ["repository_id", "number"],
        schema="git",
    )
    op.drop_index("ix_pull_requests_ci_sync_id", table_name="pull_requests", schema="git")
    op.drop_column("pull_requests", "base_branch", schema="git")
    op.drop_column("pull_requests", "ci_sync_id", schema="git")
    op.drop_index("ix_repositories_org_id_full_name", table_name="repositories", schema="git")
    op.drop_column("repositories", "branches", schema="git")
    op.drop_column("repositories", "root_paths", schema="git")
    op.drop_column("repositories", "installation_id", schema="git")
    op.drop_index("ix_installations_org_id_status", table_name="installations", schema="git")
    op.drop_index("uq_installations_provider_external_id", table_name="installations", schema="git")
    op.drop_table("installations", schema="git")

"""evidence module: auto-scan policy, the version watch and orphaned findings.

- ``evidence.scan_policies``: per-project opt-in (``auto_scan``), one row per project.
- ``evidence.version_watch``: one row per architecture — the newest version the background sweeper
  already processed (orphans marked) and whether its scan still waits for a free slot.
- ``evidence.findings.orphaned_at``: the finding's component/connection is gone from the newest
  version (cleared on restore). Evidence rows already had ``orphaned_at``.
- ``versions.versions(created_at)``: the sweeper's cross-tenant "newest versions" window.

No foreign keys, as everywhere in this schema.

Revision ID: 0009_evidence_auto_scan
Revises: 0008_git_repository_architecture
Create Date: 2026-12-01 16:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009_evidence_auto_scan"
down_revision: str | None = "0008_git_repository_architecture"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "evidence"


def upgrade() -> None:
    op.create_table(
        "scan_policies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("auto_scan", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("updated_by", postgresql.JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        schema=SCHEMA,
    )
    op.create_index(
        "uq_scan_policies_org_id_project_id",
        "scan_policies",
        ["org_id", "project_id"],
        unique=True,
        schema=SCHEMA,
    )
    op.create_table(
        "version_watch",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("architecture_id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("last_version_id", sa.Uuid(), nullable=False),
        sa.Column("scan_pending", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_version_watch_org_id_architecture_id", "version_watch", ["org_id", "architecture_id"], schema=SCHEMA
    )
    op.create_index(
        "ix_version_watch_scan_pending",
        "version_watch",
        ["scan_pending"],
        schema=SCHEMA,
        postgresql_where=sa.text("scan_pending"),
    )
    op.add_column("findings", sa.Column("orphaned_at", sa.DateTime(timezone=True), nullable=True), schema=SCHEMA)
    op.create_index(
        "ix_findings_org_id_architecture_id_orphaned_at",
        "findings",
        ["org_id", "architecture_id", "orphaned_at"],
        schema=SCHEMA,
    )
    op.create_index("ix_versions_created_at", "versions", ["created_at"], schema="versions")


def downgrade() -> None:
    op.drop_index("ix_versions_created_at", table_name="versions", schema="versions")
    op.drop_index("ix_findings_org_id_architecture_id_orphaned_at", table_name="findings", schema=SCHEMA)
    op.drop_column("findings", "orphaned_at", schema=SCHEMA)
    op.drop_table("version_watch", schema=SCHEMA)
    op.drop_table("scan_policies", schema=SCHEMA)

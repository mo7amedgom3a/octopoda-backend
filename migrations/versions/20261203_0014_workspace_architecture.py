"""execution module: a sandbox workspace remembers the architecture it was opened for.

The architecture Terminal page finds the caller's live workbench by architecture, so the link is a
column (nullable: project-level workspaces and scan sandboxes have none), indexed per org.

Revision ID: 0014_workspace_architecture
Revises: 0013_agent_embedding_dimensions
Create Date: 2026-12-03 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014_workspace_architecture"
down_revision: str | None = "0013_agent_embedding_dimensions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("workspaces", sa.Column("architecture_id", sa.Uuid(), nullable=True), schema="execution")
    op.create_index(
        "ix_workspaces_org_id_architecture_id_created_at",
        "workspaces",
        ["org_id", "architecture_id", "created_at"],
        schema="execution",
    )


def downgrade() -> None:
    op.drop_index("ix_workspaces_org_id_architecture_id_created_at", "workspaces", schema="execution")
    op.drop_column("workspaces", "architecture_id", schema="execution")

"""git module: bind a repository to the architecture it syncs into.

A repository sync imports ``plan.json`` into one architecture, so the binding needs the target. The
column is nullable (a binding made before an architecture exists stays valid) and, like every
reference in this schema, has no foreign key: the git service validates it against ``projects``.

Revision ID: 0008_git_repository_architecture
Revises: 0007_evidence_findings
Create Date: 2026-12-01 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_git_repository_architecture"
down_revision: str | None = "0007_evidence_findings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ix_repositories_org_id_architecture_id"


def upgrade() -> None:
    op.add_column("repositories", sa.Column("architecture_id", sa.Uuid(), nullable=True), schema="git")
    op.create_index(_INDEX, "repositories", ["org_id", "architecture_id"], schema="git")


def downgrade() -> None:
    op.drop_index(_INDEX, table_name="repositories", schema="git")
    op.drop_column("repositories", "architecture_id", schema="git")

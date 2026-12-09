"""cost: per-architecture usage assumptions (what a cost scenario's "Apply" keeps from usage levers).

- ``cost.usage_assumptions`` — one row per architecture: the usage profile, estimate-wide usage
  overrides and per-component usage (keyed by ``cmp_…`` id). The live estimate and evidence
  snapshots read it, so both price the same workload.

Revision ID: 0016_cost_usage_assumptions
Revises: 0015_git_github_app
Create Date: 2026-12-05 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016_cost_usage_assumptions"
down_revision: str | None = "0015_git_github_app"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "usage_assumptions",
        sa.Column("architecture_id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("profile", sa.String(length=16), nullable=False),
        sa.Column("usage_overrides", postgresql.JSONB(), nullable=False),
        sa.Column("service_usage", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("architecture_id"),
        schema="cost",
    )
    op.create_index("ix_usage_assumptions_org_id", "usage_assumptions", ["org_id"], schema="cost")


def downgrade() -> None:
    op.drop_index("ix_usage_assumptions_org_id", table_name="usage_assumptions", schema="cost")
    op.drop_table("usage_assumptions", schema="cost")

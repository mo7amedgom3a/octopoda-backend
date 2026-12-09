"""terraform: generation plans (how an architecture becomes Terraform, reviewed before use).

- ``terraform.plans`` — one row per plan: the graph revision it was written against, the
  ``TerraformGenerationSpec`` (JSONB, snake_case), its status (draft, approved, stale,
  superseded), the sandbox validation report, and who wrote and approved it.

Revision ID: 0017_terraform_plans
Revises: 0016_cost_usage_assumptions
Create Date: 2026-12-05 18:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0017_terraform_plans"
down_revision: str | None = "0016_cost_usage_assumptions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "plans",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("architecture_id", sa.Uuid(), nullable=False),
        sa.Column("base_revision", sa.Integer(), nullable=False),
        sa.Column("spec", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("validation", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("created_by", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False),
        sa.Column("approved_by", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        schema="terraform",
    )
    op.create_index(
        "ix_plans_org_id_architecture_id_created_at",
        "plans",
        ["org_id", "architecture_id", "created_at"],
        schema="terraform",
    )
    op.create_index(
        "ix_plans_architecture_id_status", "plans", ["architecture_id", "status"], schema="terraform"
    )


def downgrade() -> None:
    op.drop_index("ix_plans_architecture_id_status", table_name="plans", schema="terraform")
    op.drop_index("ix_plans_org_id_architecture_id_created_at", table_name="plans", schema="terraform")
    op.drop_table("plans", schema="terraform")

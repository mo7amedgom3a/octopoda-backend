"""execution module: sandbox workspaces and terminal-ticket audit.

The Go execution engine owns runtime state (containerd); these tables hold the desired state and
lifecycle status written by ``WorkspaceLifecycleWorkflow``.

Revision ID: 0006_execution_workspaces
Revises: 0005_cost_pricing
Create Date: 2026-11-30 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_execution_workspaces"
down_revision: str | None = "0005_cost_pricing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSONB = postgresql.JSONB(none_as_null=True, astext_type=sa.Text())
_SCHEMA = "execution"


def upgrade() -> None:
    op.execute(f'CREATE SCHEMA IF NOT EXISTS "{_SCHEMA}"')
    op.create_table(
        "workspaces",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("created_by", _JSONB, nullable=False),
        sa.Column("profile", sa.String(length=32), nullable=False),
        sa.Column("image_key", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("node_id", sa.String(length=128), nullable=True),
        sa.Column("container_id", sa.String(length=128), nullable=True),
        sa.Column("runtime", sa.String(length=32), nullable=True),
        sa.Column("workflow_id", sa.String(length=255), nullable=True),
        sa.Column("error", _JSONB, nullable=True),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workspaces")),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_workspaces_org_id_idempotency_key",
        "workspaces",
        ["org_id", "idempotency_key"],
        unique=True,
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_workspaces_org_id_project_id_created_at",
        "workspaces",
        ["org_id", "project_id", "created_at"],
        unique=False,
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_workspaces_org_id_status", "workspaces", ["org_id", "status"], unique=False, schema=_SCHEMA
    )

    op.create_table(
        "terminal_tickets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("issued_to", _JSONB, nullable=False),
        sa.Column("jti", sa.String(length=64), nullable=False),
        sa.Column("node_id", sa.String(length=128), nullable=True),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_terminal_tickets")),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_terminal_tickets_org_id_workspace_id_issued_at",
        "terminal_tickets",
        ["org_id", "workspace_id", "issued_at"],
        unique=False,
        schema=_SCHEMA,
    )
    op.create_index("uq_terminal_tickets_jti", "terminal_tickets", ["jti"], unique=True, schema=_SCHEMA)


def downgrade() -> None:
    op.drop_table("terminal_tickets", schema=_SCHEMA)
    op.drop_table("workspaces", schema=_SCHEMA)
    op.execute(f'DROP SCHEMA IF EXISTS "{_SCHEMA}"')

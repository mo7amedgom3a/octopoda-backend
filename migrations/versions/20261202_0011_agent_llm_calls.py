"""agents module: one row per model call of a run (A-AG-01 tracing), and the run's event cursor.

``agents.llm_calls`` keeps which node of which agent called which model, with tokens, latency and
cost, so a run's ``input_tokens`` / ``output_tokens`` / ``cost_micros`` can be explained.
``agents.runs.last_seq`` is the last streamed event number, so a durable run that resumes (after an
interrupt or a worker crash) keeps numbering its ``agent.*`` events where it stopped.

Revision ID: 0011_agent_llm_calls
Revises: 0010_agent_runs_agent_report
Create Date: 2026-12-02 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_agent_llm_calls"
down_revision: str | None = "0010_agent_runs_agent_report"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "runs", sa.Column("last_seq", sa.Integer(), nullable=False, server_default="0"), schema="agents"
    )
    op.alter_column("runs", "last_seq", server_default=None, schema="agents")  # backfill only
    op.create_table(
        "llm_calls",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("agent", sa.String(32), nullable=False),
        sa.Column("node", sa.String(64), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("cost_micros", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        schema="agents",
    )
    op.create_index("ix_llm_calls_run_id", "llm_calls", ["run_id"], schema="agents")
    op.create_index("ix_llm_calls_org_id_created_at", "llm_calls", ["org_id", "created_at"], schema="agents")


def downgrade() -> None:
    op.drop_index("ix_llm_calls_org_id_created_at", table_name="llm_calls", schema="agents")
    op.drop_index("ix_llm_calls_run_id", table_name="llm_calls", schema="agents")
    op.drop_table("llm_calls", schema="agents")
    op.drop_column("runs", "last_seq", schema="agents")

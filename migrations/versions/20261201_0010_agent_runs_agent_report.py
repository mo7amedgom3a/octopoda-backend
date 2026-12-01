"""agents module: which specialist a run started with, and its final report.

``agents.runs.agent`` (the ``AgentKind``: planner, chat, iac, security, cost, reviewer, advisor)
and ``agents.runs.report`` (reply, plan, review verdict, cost delta). Filled by the mock runtime
today and by the LangGraph runtime later; the column contract is the same.

Revision ID: 0010_agent_runs_agent_report
Revises: 0009_evidence_auto_scan
Create Date: 2026-12-01 18:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010_agent_runs_agent_report"
down_revision: str | None = "0009_evidence_auto_scan"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("agent", sa.String(32), nullable=False, server_default="chat"), schema="agents")
    op.alter_column("runs", "agent", server_default=None, schema="agents")
    op.add_column("runs", sa.Column("report", postgresql.JSONB(), nullable=True), schema="agents")


def downgrade() -> None:
    op.drop_column("runs", "report", schema="agents")
    op.drop_column("runs", "agent", schema="agents")

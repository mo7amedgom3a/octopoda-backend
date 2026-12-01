"""evidence module: one display row per finding per version.

Findings are the mutable display/status projection over immutable evidence rows. A re-run of the
same scan must update ``last_seen_at``/``evidence_id`` instead of duplicating the finding, so the
natural key ``(org_id, version_id, fingerprint)`` becomes a unique index. Evidence itself stays
append-only and is deduplicated by ``(org_id, idempotency_key)`` (index created in 0002).

Revision ID: 0007_evidence_findings
Revises: 0006_execution_workspaces
Create Date: 2026-11-30 11:30:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007_evidence_findings"
down_revision: str | None = "0006_execution_workspaces"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "uq_findings_org_id_version_id_fingerprint"


def upgrade() -> None:
    op.create_index(
        _INDEX,
        "findings",
        ["org_id", "version_id", "fingerprint"],
        unique=True,
        schema="evidence",
    )


def downgrade() -> None:
    op.drop_index(_INDEX, table_name="findings", schema="evidence")

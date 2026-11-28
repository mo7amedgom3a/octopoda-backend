"""catalog resource attributes: default_value is optional.

Most provider attributes have no default, and the catalog must be able to say "no default" without
inventing a value. The column was created NOT NULL by 0002.

Revision ID: 0004_catalog_attr_default
Revises: 0003_catalog_icons
Create Date: 2026-11-28 15:10:00.000000
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_catalog_attr_default"
down_revision: str | None = "0003_catalog_icons"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "resource_attributes",
        "default_value",
        existing_type=postgresql.JSONB(),
        nullable=True,
        schema="catalog",
    )


def downgrade() -> None:
    op.alter_column(
        "resource_attributes",
        "default_value",
        existing_type=postgresql.JSONB(),
        nullable=False,
        schema="catalog",
    )

"""Versions tables (Postgres schema ``versions``). Append-only."""

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mixins import CreatedAtMixin, IdMixin, TenantMixin
from app.core.db.types import JSONB, index, str_enum
from app.modules.versions.domain.value_objects import VersionStatus

SCHEMA = "versions"


class VersionRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "versions"
    __table_args__ = (
        index("versions", "architecture_id", "seq", unique=True),
        index("versions", "org_id", "architecture_id"),
        index("versions", "architecture_id", "graph_hash"),
        index("versions", "architecture_id", "source_commit"),
        index("versions", "created_at"),
        {"schema": SCHEMA},
    )

    project_id: Mapped[UUID] = mapped_column(sa.Uuid())
    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    seq: Mapped[int] = mapped_column(sa.Integer())
    label: Mapped[str] = mapped_column(sa.String(32))
    parent_version_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    change_set_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    graph_revision: Mapped[int] = mapped_column(sa.BigInteger())
    status: Mapped[VersionStatus] = mapped_column(str_enum(VersionStatus))
    message: Mapped[str] = mapped_column(sa.Text())
    decision_record: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONB)
    graph_hash: Mapped[str] = mapped_column(sa.String(64))
    schema_version: Mapped[str] = mapped_column(sa.String(16))
    snapshot_uri: Mapped[str | None] = mapped_column(sa.Text())
    layout: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    source_commit: Mapped[str | None] = mapped_column(sa.String(64))
    created_by: Mapped[dict[str, Any]] = mapped_column(JSONB)


class VersionEvidenceRow(TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "version_evidence"
    __table_args__ = (
        index("version_evidence", "org_id", "evidence_id"),
        {"schema": SCHEMA},
    )

    version_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    evidence_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)


class ShareLinkRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "share_links"
    __table_args__ = (
        index("share_links", "token_hash", unique=True),
        index("share_links", "org_id", "version_id"),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    version_id: Mapped[UUID] = mapped_column(sa.Uuid())
    token_hash: Mapped[str] = mapped_column(sa.Text())
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    created_by: Mapped[UUID] = mapped_column(sa.Uuid())
    revoked_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))

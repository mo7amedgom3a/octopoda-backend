"""Execution tables (Postgres schema ``execution``)."""

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mixins import IdMixin, TenantMixin, TimestampsMixin
from app.core.db.types import JSONB, index, str_enum
from app.modules.execution.domain.value_objects import ImageKey, Profile, WorkspaceStatus

SCHEMA = "execution"


class WorkspaceRow(IdMixin, TenantMixin, TimestampsMixin, Base):
    __tablename__ = "workspaces"
    __table_args__ = (
        index("workspaces", "org_id", "idempotency_key", unique=True),
        index("workspaces", "org_id", "project_id", "created_at"),
        index("workspaces", "org_id", "status"),
        index("workspaces", "org_id", "architecture_id", "created_at"),
        {"schema": SCHEMA},
    )

    project_id: Mapped[UUID] = mapped_column(sa.Uuid())
    architecture_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    created_by: Mapped[dict[str, Any]] = mapped_column(JSONB)
    profile: Mapped[Profile] = mapped_column(str_enum(Profile))
    image_key: Mapped[ImageKey] = mapped_column(str_enum(ImageKey))
    status: Mapped[WorkspaceStatus] = mapped_column(str_enum(WorkspaceStatus))
    node_id: Mapped[str | None] = mapped_column(sa.String(128))
    container_id: Mapped[str | None] = mapped_column(sa.String(128))
    runtime: Mapped[str | None] = mapped_column(sa.String(32))
    workflow_id: Mapped[str | None] = mapped_column(sa.String(255))
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    idempotency_key: Mapped[str] = mapped_column(sa.String(255))
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    ready_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class TerminalTicketRow(IdMixin, TenantMixin, Base):
    __tablename__ = "terminal_tickets"
    __table_args__ = (
        index("terminal_tickets", "org_id", "workspace_id", "issued_at"),
        index("terminal_tickets", "jti", unique=True),
        {"schema": SCHEMA},
    )

    workspace_id: Mapped[UUID] = mapped_column(sa.Uuid())
    issued_to: Mapped[dict[str, Any]] = mapped_column(JSONB)
    jti: Mapped[str] = mapped_column(sa.String(64))
    node_id: Mapped[str | None] = mapped_column(sa.String(128))
    issued_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))

"""Projects tables (Postgres schema ``projects``)."""

from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mixins import ArchivedMixin, CreatedAtMixin, IdMixin, TenantMixin, TimestampsMixin
from app.core.db.types import index, str_enum
from app.modules.projects.domain.value_objects import Environment, ScopeLevel
from app.shared.vocabulary import Provider

SCHEMA = "projects"


class ProjectRow(IdMixin, TenantMixin, TimestampsMixin, ArchivedMixin, Base):
    __tablename__ = "projects"
    __table_args__ = (index("projects", "org_id", "slug", unique=True), {"schema": SCHEMA})

    slug: Mapped[str] = mapped_column(sa.String(64))
    name: Mapped[str] = mapped_column(sa.Text())
    description: Mapped[str | None] = mapped_column(sa.Text())
    created_by: Mapped[UUID | None] = mapped_column(sa.Uuid())


class ArchitectureRow(IdMixin, TenantMixin, TimestampsMixin, ArchivedMixin, Base):
    __tablename__ = "architectures"
    __table_args__ = (
        index("architectures", "org_id", "project_id"),
        index("architectures", "project_id", "slug", unique=True),
        {"schema": SCHEMA},
    )

    project_id: Mapped[UUID] = mapped_column(sa.Uuid())
    slug: Mapped[str] = mapped_column(sa.String(64))
    name: Mapped[str] = mapped_column(sa.Text())
    provider: Mapped[Provider] = mapped_column(str_enum(Provider))
    region: Mapped[str] = mapped_column(sa.String(32))
    environment: Mapped[Environment] = mapped_column(str_enum(Environment))
    description: Mapped[str | None] = mapped_column(sa.Text())
    created_by: Mapped[UUID | None] = mapped_column(sa.Uuid())


class ArchitectureTargetRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "architecture_targets"
    __table_args__ = (
        index("architecture_targets", "org_id", "architecture_id"),
        index("architecture_targets", "architecture_id", "provider", "scope_alias", unique=True),
        {"schema": SCHEMA},
    )

    architecture_id: Mapped[UUID] = mapped_column(sa.Uuid())
    provider: Mapped[Provider] = mapped_column(str_enum(Provider))
    scope_level: Mapped[ScopeLevel] = mapped_column(str_enum(ScopeLevel))
    scope_alias: Mapped[str] = mapped_column(sa.Text())
    default_region: Mapped[str] = mapped_column(sa.String(32))
    provider_schema_version: Mapped[str | None] = mapped_column(sa.Text())

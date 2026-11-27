"""Identity tables (Postgres schema ``identity``)."""

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db.base import Base
from app.core.db.mixins import CreatedAtMixin, IdMixin, SoftDeleteMixin, TenantMixin, TimestampsMixin
from app.core.db.types import JSONB, TEXT_ARRAY, UUID_ARRAY, index, str_enum
from app.modules.identity.domain.value_objects import Plan, Role, TokenKind

SCHEMA = "identity"


class OrganizationRow(IdMixin, TimestampsMixin, SoftDeleteMixin, Base):
    __tablename__ = "organizations"
    __table_args__ = (index("organizations", "slug", unique=True), {"schema": SCHEMA})

    slug: Mapped[str] = mapped_column(sa.String(64))
    name: Mapped[str] = mapped_column(sa.Text())
    plan: Mapped[Plan] = mapped_column(str_enum(Plan))
    home_region: Mapped[str] = mapped_column(sa.String(32))
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB)


class UserRow(IdMixin, TimestampsMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        index("users", "email", unique=True),
        index("users", "external_subject", unique=True),
        {"schema": SCHEMA},
    )

    external_subject: Mapped[str] = mapped_column(sa.Text())
    email: Mapped[str] = mapped_column(sa.Text())
    name: Mapped[str | None] = mapped_column(sa.Text())
    avatar_url: Mapped[str | None] = mapped_column(sa.Text())
    last_seen_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class MembershipRow(IdMixin, TenantMixin, TimestampsMixin, Base):
    __tablename__ = "memberships"
    __table_args__ = (
        index("memberships", "org_id", "user_id", unique=True),
        index("memberships", "user_id"),
        {"schema": SCHEMA},
    )

    user_id: Mapped[UUID] = mapped_column(sa.Uuid())
    role: Mapped[Role] = mapped_column(str_enum(Role))
    can_approve_proofs: Mapped[bool] = mapped_column(sa.Boolean())
    invited_by: Mapped[UUID | None] = mapped_column(sa.Uuid())
    removed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class InvitationRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "invitations"
    __table_args__ = (
        index("invitations", "token_hash", unique=True),
        index("invitations", "org_id", "email"),
        {"schema": SCHEMA},
    )

    email: Mapped[str] = mapped_column(sa.Text())
    role: Mapped[Role] = mapped_column(str_enum(Role))
    token_hash: Mapped[str] = mapped_column(sa.Text())
    invited_by: Mapped[UUID] = mapped_column(sa.Uuid())
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class ApiTokenRow(IdMixin, TenantMixin, CreatedAtMixin, Base):
    __tablename__ = "api_tokens"
    __table_args__ = (
        index("api_tokens", "token_prefix", unique=True),
        index("api_tokens", "org_id", "kind"),
        {"schema": SCHEMA},
    )

    name: Mapped[str] = mapped_column(sa.Text())
    kind: Mapped[TokenKind] = mapped_column(str_enum(TokenKind))
    token_prefix: Mapped[str] = mapped_column(sa.String(32))
    secret_hash: Mapped[str] = mapped_column(sa.Text())
    scopes: Mapped[list[str]] = mapped_column(TEXT_ARRAY)
    project_ids: Mapped[list[UUID] | None] = mapped_column(UUID_ARRAY)
    tool_permissions: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_by: Mapped[UUID | None] = mapped_column(sa.Uuid())
    last_used_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class EntitlementRow(Base):
    __tablename__ = "entitlements"
    __table_args__ = {"schema": SCHEMA}  # noqa: RUF012

    org_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    plan: Mapped[Plan] = mapped_column(str_enum(Plan))
    limits: Mapped[dict[str, Any]] = mapped_column(JSONB)
    granted_by: Mapped[UUID | None] = mapped_column(sa.Uuid())
    starts_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    ends_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))

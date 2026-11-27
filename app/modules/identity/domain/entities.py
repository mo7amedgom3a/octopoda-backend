"""Identity entities: organizations, users, memberships, invitations, API tokens, entitlements."""

from datetime import datetime
from uuid import UUID

from pydantic import Field

from app.modules.identity.domain.value_objects import (
    Limits,
    OrgSettings,
    Plan,
    Role,
    TokenKind,
    ToolPermissions,
)
from app.shared.clock import utcnow
from app.shared.entity import Entity, Record


class Organization(Entity):
    slug: str
    name: str
    plan: Plan = Plan.FREE
    home_region: str
    settings: OrgSettings = Field(default_factory=OrgSettings)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    deleted_at: datetime | None = None


class User(Entity):
    external_subject: str  # identity-provider subject (Cognito sub)
    email: str  # stored lowercase
    name: str | None = None
    avatar_url: str | None = None
    last_seen_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Membership(Entity):
    org_id: UUID
    user_id: UUID
    role: Role
    can_approve_proofs: bool = False
    invited_by: UUID | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    removed_at: datetime | None = None


class Invitation(Entity):
    org_id: UUID
    email: str
    role: Role
    token_hash: str
    invited_by: UUID
    expires_at: datetime
    accepted_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class ApiToken(Entity):
    """Machine credential for CI and MCP. The secret is shown once; only its hash is stored."""

    org_id: UUID
    name: str
    kind: TokenKind
    token_prefix: str  # public lookup part, e.g. 'oct_ab12cd34'
    secret_hash: str  # argon2id
    scopes: list[str]
    project_ids: list[UUID] | None = None
    tool_permissions: ToolPermissions = Field(default_factory=ToolPermissions)
    created_by: UUID | None = None
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class Entitlement(Record):
    org_id: UUID
    plan: Plan
    limits: Limits = Field(default_factory=Limits)
    granted_by: UUID | None = None
    starts_at: datetime = Field(default_factory=utcnow)
    ends_at: datetime | None = None
    updated_at: datetime = Field(default_factory=utcnow)

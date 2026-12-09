"""Pydantic request/response schemas (API contract, exported to OpenAPI).

Secrets never appear in a response except in ``TokenCreatedOut`` (the one-time creation payload).
Hashes are never part of any schema.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.modules.identity.domain.value_objects import Plan, Role, Scope, TokenKind


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class OrganizationOut(ApiModel):
    id: str  # org_...
    slug: str
    name: str
    plan: Plan
    home_region: str


class ActorOut(ApiModel):
    type: str  # user | agent | ci | system
    id: str
    name: str | None = None


class MembershipOut(ApiModel):
    organization: OrganizationOut
    role: Role | None = None  # None for a machine token (no membership)


class DevTokenIn(ApiModel):
    email: str = Field(
        default="dev@octopoda.local",
        min_length=3,
        max_length=254,
        pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
    )
    name: str | None = Field(default=None, max_length=80)
    org_slug: str = Field(default="acme", min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$")


class DevTokenOut(ApiModel):
    access_token: str
    token_type: str = "Bearer"  # noqa: S105 - scheme name, not a secret
    expires_at: datetime
    actor: ActorOut
    organization: OrganizationOut
    role: Role
    scopes: list[str]


class MeOut(ApiModel):
    actor: ActorOut
    memberships: list[MembershipOut]
    scopes: list[str]


class OrgOut(ApiModel):
    organization: OrganizationOut
    role: Role | None = None


class CreateOrgIn(ApiModel):
    name: str = Field(min_length=2, max_length=80)
    slug: str | None = Field(default=None, min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$")


class TokenOut(ApiModel):
    id: str  # tok_...
    name: str
    kind: TokenKind
    token_prefix: str
    scopes: list[str]
    project_ids: list[str] | None = None
    #: Tool names switched off on this token (an empty list means every scoped tool is available).
    disabled_tools: list[str] = Field(default_factory=list)
    created_at: datetime
    #: The person who minted it (``usr_…``); ``None`` for pre-migration tokens.
    created_by: str | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None


class TokenCreatedOut(TokenOut):
    secret: str  # the full oct_..._... value, shown exactly once


class TokenPageOut(ApiModel):
    data: list[TokenOut]
    next_cursor: str | None = None


class CreateTokenIn(ApiModel):
    name: str = Field(min_length=2, max_length=80)
    kind: TokenKind
    scopes: list[Scope] | None = None
    project_ids: list[str] | None = None
    expires_at: datetime | None = None
    #: Optional per-tool switches (e.g. ["sandbox_scan", "propose_changes"]).
    disabled_tools: list[str] | None = Field(default=None, max_length=50)

"""Cross-module authorization vocabulary: roles, scopes, principals and the resolved actor.

These live in the shared kernel, not in ``identity``, because more than one module persists or
checks them: ``identity`` stores roles on memberships and scopes on API tokens, and ``warehouse`` /
``mcp`` / ``agents`` will check "role >= engineer" and scope presence. Modules may not import each
other, so the vocabulary is shared.

Pure data and pure rules — no web, ORM or I/O. Role ↔ scope policy is encoded **once**, here, and
tested as a matrix (see the identity README for the product-level table).
"""

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from app.shared.vocabulary import ActorRef


class Role(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    ENGINEER = "engineer"
    VIEWER = "viewer"


class Scope(StrEnum):
    """Capability strings carried by API tokens (and derived from a role for people)."""

    ARCH_READ = "arch:read"
    ARCH_PROPOSE = "arch:propose"
    ARCH_WRITE = "arch:write"
    EVIDENCE_READ = "evidence:read"
    TEMPLATE_READ = "template:read"
    RUNS_WRITE = "runs:write"
    PROOFS_REQUEST = "proofs:request"
    BILLING_READ = "billing:read"
    ADMIN = "admin"


ROLE_RANK: dict[Role, int] = {
    Role.VIEWER: 0,
    Role.ENGINEER: 1,
    Role.ADMIN: 2,
    Role.OWNER: 3,
}


VIEWER_SCOPES: frozenset[Scope] = frozenset(
    {Scope.ARCH_READ, Scope.EVIDENCE_READ, Scope.TEMPLATE_READ, Scope.BILLING_READ}
)
ENGINEER_SCOPES: frozenset[Scope] = VIEWER_SCOPES | {
    Scope.ARCH_PROPOSE,
    Scope.ARCH_WRITE,
    Scope.RUNS_WRITE,
    Scope.PROOFS_REQUEST,
}
ADMIN_SCOPES: frozenset[Scope] = ENGINEER_SCOPES | {Scope.ADMIN}

#: Role → capabilities. Admin and owner are intentionally identical for the MVP; billing and org
#: deletion are gated by role, not by an extra scope.
ROLE_SCOPES: dict[Role, frozenset[Scope]] = {
    Role.OWNER: ADMIN_SCOPES,
    Role.ADMIN: ADMIN_SCOPES,
    Role.ENGINEER: ENGINEER_SCOPES,
    Role.VIEWER: VIEWER_SCOPES,
}


def coerce_role(value: str | Role | None) -> Role | None:
    if value is None:
        return None
    return value if isinstance(value, Role) else Role(value)


def role_at_least(role: str | Role | None, minimum: str | Role) -> bool:
    """True when ``role`` is at or above ``minimum``. An unknown/absent role is never enough."""
    current = coerce_role(role)
    if current is None:
        return False
    return ROLE_RANK[current] >= ROLE_RANK[Role(minimum) if isinstance(minimum, str) else minimum]


def scopes_for_role(role: str | Role | None) -> frozenset[str]:
    """Capabilities a person with this role has. Unknown role → no scopes."""
    current = coerce_role(role)
    if current is None:
        return frozenset()
    return frozenset(scope.value for scope in ROLE_SCOPES[current])


def has_scope(scopes: frozenset[str] | set[str], scope: str | Scope) -> bool:
    return (scope.value if isinstance(scope, Scope) else scope) in scopes


@dataclass(frozen=True, slots=True)
class Principal:
    """Who is calling, before tenant resolution.

    A person (JWT) has a ``user_id`` and no org; an API token has ``token_org_id`` and its scopes
    are already final. The organization is resolved from the request path, never trusted from the
    credential alone.
    """

    actor: ActorRef
    scopes: frozenset[str]
    role: Role | None = None
    user_id: UUID | None = None
    token_id: UUID | None = None
    token_org_id: UUID | None = None
    project_ids: list[UUID] | None = None
    #: Tools switched off on this token (``identity.api_tokens.tool_permissions``).
    disabled_tools: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class ActorContext:
    """The resolved caller for one request: actor + tenant + effective role and scopes."""

    actor: ActorRef
    org_id: UUID
    org_slug: str
    role: Role | None
    scopes: frozenset[str]
    project_ids: list[UUID] | None = None
    token_id: UUID | None = None

    def has_scope(self, scope: str | Scope) -> bool:
        return has_scope(self.scopes, scope)

    def at_least(self, minimum: str | Role) -> bool:
        return role_at_least(self.role, minimum)

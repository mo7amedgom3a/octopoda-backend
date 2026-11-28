"""Authorization rules for identity use cases.

The role → scope mapping itself lives in the shared kernel (``app.shared.authz``) because other
modules check the same vocabulary. This file holds only the identity-specific checks.
"""

from app.core.errors import ForbiddenError
from app.modules.identity.domain.value_objects import TokenKind
from app.shared.authz import ActorContext, Role, Scope, role_at_least, scopes_for_role

#: Default capabilities per token kind when the caller does not specify scopes. Always narrowed by
#: the creator's own role.
DEFAULT_TOKEN_SCOPES: dict[TokenKind, tuple[Scope, ...]] = {
    TokenKind.CI: (Scope.ARCH_READ, Scope.ARCH_WRITE, Scope.RUNS_WRITE),
    TokenKind.MCP: (Scope.ARCH_READ, Scope.ARCH_PROPOSE, Scope.EVIDENCE_READ),
    TokenKind.PERSONAL: (Scope.ARCH_READ, Scope.ARCH_PROPOSE, Scope.EVIDENCE_READ),
}


def require_role(actor: ActorContext, minimum: Role) -> None:
    if not role_at_least(actor.role, minimum):
        raise ForbiddenError(
            f"This action requires the {minimum.value} role or higher",
            code="OCTO_ID_403_ROLE_REQUIRED",
        )


def ensure_scopes_within(actor: ActorContext, scopes: tuple[Scope, ...]) -> None:
    """A token can never be more powerful than the person who minted it."""
    allowed = scopes_for_role(actor.role)
    excess = sorted(scope.value for scope in scopes if scope.value not in allowed)
    if excess:
        raise ForbiddenError(
            f"Scopes exceed the caller's role: {', '.join(excess)}",
            code="OCTO_ID_403_SCOPE_ESCALATION",
        )

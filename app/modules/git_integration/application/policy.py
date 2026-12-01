"""Git integration authorization and codes.

Binding a repository is configuration (admin, or a token with ``admin``); starting a sync is a
write-shaped action (engineer, or ``arch:write``/``arch:propose``) — it only ever *proposes*;
reading bindings, syncs and the comment is a project read.
"""

from app.core.errors import ForbiddenError, NotFoundError
from app.shared.authz import ActorContext, Role, Scope, role_at_least

ERROR_FORBIDDEN = "OCTO_GIT_403_FORBIDDEN"
ERROR_NOT_FOUND = "OCTO_GIT_404_NOT_FOUND"
ERROR_CONFLICT = "OCTO_GIT_409_ALREADY_BOUND"
ERROR_INVALID = "OCTO_GIT_422_INVALID"
ERROR_IDEMPOTENCY = "OCTO_GIT_409_IDEMPOTENCY_MISMATCH"


def _require(actor: ActorContext, role: Role, scopes: tuple[Scope, ...], action: str) -> None:
    if actor.role is not None:
        if not role_at_least(actor.role, role):
            raise ForbiddenError(f"{action} requires the {role.value} role", code=ERROR_FORBIDDEN)
        return
    if not any(actor.has_scope(scope) for scope in scopes):
        raise ForbiddenError(
            f"{action} requires one of: {', '.join(s.value for s in scopes)}", code=ERROR_FORBIDDEN
        )


def require_admin(actor: ActorContext) -> None:
    _require(actor, Role.ADMIN, (Scope.ADMIN,), "Binding a repository")


def require_sync(actor: ActorContext) -> None:
    _require(actor, Role.ENGINEER, (Scope.ARCH_WRITE, Scope.ARCH_PROPOSE), "Starting a repository sync")


def require_read(actor: ActorContext) -> None:
    _require(actor, Role.VIEWER, (Scope.ARCH_READ,), "Reading repository syncs")


def not_found(what: str) -> NotFoundError:
    return NotFoundError(f"{what} not found", code=ERROR_NOT_FOUND)


__all__ = [
    "ERROR_CONFLICT",
    "ERROR_FORBIDDEN",
    "ERROR_IDEMPOTENCY",
    "ERROR_INVALID",
    "ERROR_NOT_FOUND",
    "not_found",
    "require_admin",
    "require_read",
    "require_sync",
]

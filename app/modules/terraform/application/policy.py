"""Authorization rules for the terraform use cases (same two-axis model as the other modules).

A person needs a role; an API token needs a scope. Tenancy is the composition root's job: the route
resolves the architecture against the caller before a service is involved.
"""

from uuid import UUID

from app.core.errors import ForbiddenError, NotFoundError
from app.shared.authz import ActorContext, Role, Scope, role_at_least

ERROR_FORBIDDEN = "OCTO_TF_403_FORBIDDEN"
ERROR_NOT_FOUND = "OCTO_TF_404_NOT_FOUND"
ERROR_PLAN = "OCTO_TF_422_PLAN"
ERROR_TARGET = "OCTO_TF_422_TARGET"
ERROR_CURSOR = "OCTO_TF_422_CURSOR"
ERROR_IDEMPOTENCY = "OCTO_TF_409_IDEMPOTENCY_MISMATCH"
ERROR_ARTIFACT = "OCTO_TF_409_EXPORT_MISSING"
ERROR_CONFLICT = "OCTO_TF_409_IMPORT_CONFLICT"

IMPORT_ROLE = Role.ENGINEER
READ_ROLE = Role.VIEWER


def require_import(actor: ActorContext) -> None:
    _require(actor, IMPORT_ROLE, Scope.ARCH_WRITE, "import")


def require_propose(actor: ActorContext) -> None:
    _require(actor, IMPORT_ROLE, Scope.ARCH_PROPOSE, "propose")


def require_read(actor: ActorContext) -> None:
    _require(actor, READ_ROLE, Scope.ARCH_READ, "read")


def ensure_project_visible(actor: ActorContext, project_id: UUID) -> None:
    """A token scoped to other projects sees ``404`` for this one (never ``403``)."""
    if actor.project_ids is not None and project_id not in actor.project_ids:
        raise NotFoundError("Project not found", code=ERROR_NOT_FOUND)


def _require(actor: ActorContext, minimum: Role, scope: Scope, action: str) -> None:
    if actor.role is not None:
        if not role_at_least(actor.role, minimum):
            raise ForbiddenError(
                f"This action requires the {minimum.value} role or higher", code=ERROR_FORBIDDEN
            )
        return
    if not actor.has_scope(scope):
        raise ForbiddenError(f"This action requires the {scope.value} scope", code=ERROR_FORBIDDEN)


__all__ = [
    "ERROR_ARTIFACT",
    "ERROR_CONFLICT",
    "ERROR_CURSOR",
    "ERROR_FORBIDDEN",
    "ERROR_IDEMPOTENCY",
    "ERROR_NOT_FOUND",
    "ERROR_PLAN",
    "ERROR_TARGET",
    "ensure_project_visible",
    "require_import",
    "require_propose",
    "require_read",
]

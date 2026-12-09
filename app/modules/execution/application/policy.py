"""Authorization rules and error codes for sandbox workspaces.

Running a sandbox is a ``runs:write`` capability (engineer+). Reading workspace status needs read
access to the project. Tenancy is proven by the composition root before a service is involved.
"""

from uuid import UUID

from app.core.errors import ForbiddenError, NotFoundError
from app.shared.authz import ActorContext, Role, Scope, role_at_least

ERROR_NOT_FOUND = "OCTO_EXEC_404_NOT_FOUND"
ERROR_FORBIDDEN = "OCTO_EXEC_403_FORBIDDEN"
ERROR_STATE = "OCTO_EXEC_409_STATE"
ERROR_IDEMPOTENCY = "OCTO_EXEC_409_IDEMPOTENCY_MISMATCH"
ERROR_LIMIT = "OCTO_EXEC_429_LIMIT"
ERROR_UNAVAILABLE = "OCTO_EXEC_503_UNAVAILABLE"
ERROR_NO_ENGINE = "OCTO_EXEC_503_NO_ENGINE"

RUN_ROLE = Role.ENGINEER
READ_ROLE = Role.VIEWER


def require_run(actor: ActorContext) -> None:
    _require(actor, RUN_ROLE, Scope.RUNS_WRITE, "run sandboxes")


def require_read(actor: ActorContext) -> None:
    _require(actor, READ_ROLE, Scope.ARCH_READ, "read sandboxes")


def ensure_project_visible(actor: ActorContext, project_id: UUID) -> None:
    """A token scoped to other projects sees ``404`` (never ``403``)."""
    if actor.project_ids is not None and project_id not in actor.project_ids:
        raise NotFoundError("Workspace not found", code=ERROR_NOT_FOUND)


def _require(actor: ActorContext, minimum: Role, scope: Scope, what: str) -> None:
    """People are checked by role, API tokens by scope (same model as the other modules)."""
    if actor.role is not None:
        if not role_at_least(actor.role, minimum):
            raise ForbiddenError(
                f"You need the {minimum.value} role or higher to {what}", code=ERROR_FORBIDDEN
            )
        return
    if not actor.has_scope(scope):
        raise ForbiddenError(f"This token lacks the {scope.value} scope", code=ERROR_FORBIDDEN)

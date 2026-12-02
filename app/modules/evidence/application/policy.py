"""Authorization and stable error codes for evidence use cases.

The same two-axis model as the rest of the system: a person needs a role, an API token needs a
scope. Tenancy is resolved by the composition root (an invisible architecture is a 404).
"""

from uuid import UUID

from app.core.errors import ForbiddenError, NotFoundError
from app.shared.authz import ActorContext, Role, Scope, role_at_least

ERROR_FORBIDDEN = "OCTO_EV_403_FORBIDDEN"
ERROR_NOT_FOUND = "OCTO_EV_404_NOT_FOUND"
ERROR_ESTIMATE = "OCTO_EV_404_ESTIMATE"
ERROR_IDEMPOTENCY = "OCTO_EV_409_IDEMPOTENCY_MISMATCH"
ERROR_RUN_STATE = "OCTO_EV_409_RUN_STATE"
ERROR_TOOL_OUTPUT = "OCTO_EV_422_TOOL_OUTPUT"
ERROR_CURSOR = "OCTO_EV_422_CURSOR"
ERROR_SANDBOX = "OCTO_EV_503_SANDBOX_UNAVAILABLE"
ERROR_TERMINAL = "OCTO_EV_503_TERMINAL_UNAVAILABLE"
ERROR_TERMINAL_BACKEND = "OCTO_EV_409_TERMINAL_BACKEND"
ERROR_WAIVER = "OCTO_EV_422_WAIVER"
ERROR_FIX = "OCTO_EV_422_FIX"

RUN_ROLE = Role.ENGINEER
READ_ROLE = Role.VIEWER


def require_run(actor: ActorContext) -> None:
    _require(actor, RUN_ROLE, Scope.RUNS_WRITE, "start a scan")


def require_read(actor: ActorContext) -> None:
    _require(actor, READ_ROLE, Scope.EVIDENCE_READ, "read evidence")


def require_policy(actor: ActorContext) -> None:
    _require(actor, Role.ADMIN, Scope.ADMIN, "change the project's scan policy")


def require_waive(actor: ActorContext) -> None:
    _require(actor, RUN_ROLE, Scope.ARCH_WRITE, "waive a finding")


def require_fix(actor: ActorContext) -> None:
    _require(actor, RUN_ROLE, Scope.ARCH_PROPOSE, "propose a fix")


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
    "ERROR_CURSOR",
    "ERROR_ESTIMATE",
    "ERROR_FIX",
    "ERROR_FORBIDDEN",
    "ERROR_IDEMPOTENCY",
    "ERROR_NOT_FOUND",
    "ERROR_RUN_STATE",
    "ERROR_SANDBOX",
    "ERROR_TERMINAL",
    "ERROR_TERMINAL_BACKEND",
    "ERROR_TOOL_OUTPUT",
    "ERROR_WAIVER",
    "ensure_project_visible",
    "require_fix",
    "require_policy",
    "require_read",
    "require_run",
    "require_waive",
]

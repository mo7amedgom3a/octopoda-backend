"""Authorization rules for layout use cases (same two-axis model as identity/projects)."""

from uuid import UUID

from app.core.errors import ForbiddenError, NotFoundError
from app.core.ids import IdPrefix, decode
from app.shared.authz import ActorContext, Role, Scope, role_at_least
from app.shared.vocabulary import ActorType

ERROR_FORBIDDEN = "OCTO_LAY_403_FORBIDDEN"
ERROR_NOT_FOUND = "OCTO_LAY_404_NOT_FOUND"


def require_capability(actor: ActorContext, *, minimum: Role, scope: Scope) -> None:
    if actor.role is not None:
        if not role_at_least(actor.role, minimum):
            raise ForbiddenError(
                f"This action requires the {minimum.value} role or higher", code=ERROR_FORBIDDEN
            )
        return
    if not actor.has_scope(scope):
        raise ForbiddenError(f"This action requires the {scope.value} scope", code=ERROR_FORBIDDEN)


def require_read(actor: ActorContext) -> None:
    require_capability(actor, minimum=Role.VIEWER, scope=Scope.ARCH_READ)


def require_write(actor: ActorContext) -> None:
    require_capability(actor, minimum=Role.ENGINEER, scope=Scope.ARCH_WRITE)


def ensure_project_visible(actor: ActorContext, project_id: UUID) -> None:
    if actor.project_ids is not None and project_id not in actor.project_ids:
        raise NotFoundError("Layout not found", code=ERROR_NOT_FOUND)


def user_id_of(actor: ActorContext) -> UUID | None:
    """The person behind the actor; a token has no per-user layout."""
    if actor.actor.type != ActorType.USER:
        return None
    try:
        return decode(actor.actor.id, IdPrefix.USER)
    except ValueError:
        return None

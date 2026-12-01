"""Authorization and data shapes for view reads (read-only module)."""

from dataclasses import dataclass
from uuid import UUID

from app.core.errors import ForbiddenError, NotFoundError
from app.shared.authz import ActorContext, Role, Scope, role_at_least

ERROR_FORBIDDEN = "OCTO_UI_403_FORBIDDEN"
ERROR_NOT_FOUND = "OCTO_UI_404_NOT_FOUND"


def require_read(actor: ActorContext) -> None:
    if actor.role is not None:
        if role_at_least(actor.role, Role.VIEWER):
            return
    elif actor.has_scope(Scope.ARCH_READ):
        return
    raise ForbiddenError("This action requires the viewer role or the arch:read scope", code=ERROR_FORBIDDEN)


def require_write(actor: ActorContext) -> None:
    """Canvas edits are graph writes: engineer+, or the ``arch:write`` scope (agents propose instead)."""
    if actor.role is not None:
        if role_at_least(actor.role, Role.ENGINEER):
            return
    elif actor.has_scope(Scope.ARCH_WRITE):
        return
    raise ForbiddenError("Editing requires the engineer role or the arch:write scope", code=ERROR_FORBIDDEN)


def ensure_project_visible(actor: ActorContext, project_id: UUID) -> None:
    if actor.project_ids is not None and project_id not in actor.project_ids:
        raise NotFoundError("Architecture not found", code=ERROR_NOT_FOUND)


@dataclass(frozen=True, slots=True)
class ViewScope:
    org_id: UUID
    project_id: UUID
    architecture_id: UUID

"""Authorization for insights reads: the same two-axis model as the rest of the API.

A person needs the viewer role; an API token needs both ``arch:read`` and ``evidence:read``,
because every dashboard mixes the architecture list with cost and findings. Org tenancy is
resolved by the composition root (an invisible org or architecture is a 404).
"""

from uuid import UUID

from app.core.errors import ForbiddenError, NotFoundError
from app.modules.insights.domain.exceptions import ERROR_FORBIDDEN
from app.shared.authz import ActorContext, Role, Scope, role_at_least

ERROR_NOT_FOUND = "OCTO_INS_404_NOT_FOUND"


def require_read(actor: ActorContext) -> None:
    if actor.role is not None:
        if not role_at_least(actor.role, Role.VIEWER):
            raise ForbiddenError("Dashboards require the viewer role or higher", code=ERROR_FORBIDDEN)
        return
    missing = [scope.value for scope in (Scope.ARCH_READ, Scope.EVIDENCE_READ) if not actor.has_scope(scope)]
    if missing:
        raise ForbiddenError(f"Dashboards require the {', '.join(missing)} scope", code=ERROR_FORBIDDEN)


def can_read_activity(actor: ActorContext) -> bool:
    """Audit events are for owners and admins (or an admin-scoped token)."""
    if actor.role is not None:
        return role_at_least(actor.role, Role.ADMIN)
    return actor.has_scope(Scope.ADMIN)


def ensure_project_visible(actor: ActorContext, project_id: UUID) -> None:
    """A token pinned to other projects sees ``404`` for this one (never ``403``)."""
    if actor.project_ids is not None and project_id not in actor.project_ids:
        raise NotFoundError("Architecture not found", code=ERROR_NOT_FOUND)


__all__ = ["ERROR_NOT_FOUND", "can_read_activity", "ensure_project_visible", "require_read"]

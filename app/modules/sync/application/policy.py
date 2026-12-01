"""Sync authorization and stable codes.

Reading Sync Health is a project read (viewer, or the ``arch:read`` scope). Recording attempts is
internal: it happens through ``SyncReporter`` inside an already-authorized action.
"""

from app.core.errors import ForbiddenError
from app.shared.authz import ActorContext, Role, Scope, role_at_least

ERROR_FORBIDDEN = "OCTO_SYNC_403_FORBIDDEN"
ERROR_NOT_FOUND = "OCTO_SYNC_404_NOT_FOUND"
ERROR_UNKNOWN_ADAPTER = "OCTO_SYNC_422_UNKNOWN_ADAPTER"
ERROR_INVALID = "OCTO_SYNC_422_INVALID"


def require_read(actor: ActorContext) -> None:
    if actor.role is not None:
        if not role_at_least(actor.role, Role.VIEWER):
            raise ForbiddenError("Sync Health requires the viewer role", code=ERROR_FORBIDDEN)
        return
    if not actor.has_scope(Scope.ARCH_READ):
        raise ForbiddenError("Sync Health requires the arch:read scope", code=ERROR_FORBIDDEN)


__all__ = ["ERROR_FORBIDDEN", "ERROR_INVALID", "ERROR_NOT_FOUND", "ERROR_UNKNOWN_ADAPTER", "require_read"]

"""Who may read the audit log: owners and admins (people), or tokens with the ``admin`` scope."""

from app.core.errors import ForbiddenError
from app.shared.authz import ActorContext, Role, Scope, role_at_least

ERROR_FORBIDDEN = "OCTO_AUD_403_FORBIDDEN"
ERROR_INVALID = "OCTO_AUD_422_INVALID"


def require_audit_reader(actor: ActorContext) -> None:
    if actor.role is not None:
        if not role_at_least(actor.role, Role.ADMIN):
            raise ForbiddenError("Reading the audit log requires the admin role", code=ERROR_FORBIDDEN)
        return
    if not actor.has_scope(Scope.ADMIN):
        raise ForbiddenError("Reading the audit log requires the admin scope", code=ERROR_FORBIDDEN)


__all__ = ["ERROR_FORBIDDEN", "ERROR_INVALID", "require_audit_reader"]

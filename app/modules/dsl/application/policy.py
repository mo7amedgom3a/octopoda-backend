"""Authorization and limits for the dsl use cases.

Reading/compiling text is a read: compile never writes (the change set it feeds is authorized by
the warehouse). Tenancy is resolved by the route before a service is involved.
"""

from app.core.errors import ForbiddenError
from app.shared.authz import ActorContext, Role, Scope, role_at_least

ERROR_FORBIDDEN = "OCTO_DSL_403_FORBIDDEN"
ERROR_NOT_FOUND = "OCTO_DSL_404_NOT_FOUND"
ERROR_TOO_LARGE = "OCTO_DSL_413_TOO_LARGE"

MAX_TEXT_BYTES = 256 * 1024
MAX_DECLARATIONS = 2000
MAX_DEPTH = 12


def require_read(actor: ActorContext) -> None:
    if actor.role is not None:
        if not role_at_least(actor.role, Role.VIEWER):
            raise ForbiddenError("This action requires the viewer role", code=ERROR_FORBIDDEN)
        return
    if not actor.has_scope(Scope.ARCH_READ):
        raise ForbiddenError(f"This action requires the {Scope.ARCH_READ.value} scope", code=ERROR_FORBIDDEN)


__all__ = [
    "ERROR_FORBIDDEN",
    "ERROR_NOT_FOUND",
    "ERROR_TOO_LARGE",
    "MAX_DECLARATIONS",
    "MAX_DEPTH",
    "MAX_TEXT_BYTES",
    "require_read",
]

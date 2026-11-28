"""Authorization rules for projects use cases.

Two axes, because the API has two kinds of caller:

- a **person** carries a role from their membership → checked with ``role_at_least``;
- an **API token** carries no role, only scopes → checked with ``ActorContext.has_scope``.

Everything else here (visibility of a project inside the caller's tenant, the archived-write rule)
is a project rule, so it lives in this module rather than in ``identity``.
"""

from datetime import datetime
from uuid import UUID

from app.core.errors import ConflictError, ForbiddenError, NotFoundError
from app.core.ids import IdPrefix, decode
from app.modules.projects.domain.entities import Project
from app.shared.authz import ActorContext, Role, Scope, role_at_least
from app.shared.vocabulary import ActorType

#: Same string identity raises, so a client has one code for "your role is too low".
ERROR_ROLE_REQUIRED = "OCTO_ID_403_ROLE_REQUIRED"
ERROR_SCOPE_REQUIRED = "OCTO_PRJ_403_SCOPE_REQUIRED"
ERROR_PROJECT_NOT_FOUND = "OCTO_PRJ_404_NOT_FOUND"
ERROR_ARCHITECTURE_NOT_FOUND = "OCTO_PRJ_404_ARCH_NOT_FOUND"
ERROR_ARCHIVED = "OCTO_PRJ_409_ARCHIVED"


def require_capability(actor: ActorContext, *, minimum: Role, scope: Scope) -> None:
    """A person needs the role; a token needs the scope. Neither is ever satisfied by the other."""
    if actor.role is not None:
        if not role_at_least(actor.role, minimum):
            raise ForbiddenError(
                f"This action requires the {minimum.value} role or higher",
                code=ERROR_ROLE_REQUIRED,
            )
        return
    if not actor.has_scope(scope):
        raise ForbiddenError(
            f"This action requires the {scope.value} scope",
            code=ERROR_SCOPE_REQUIRED,
        )


def require_read(actor: ActorContext) -> None:
    require_capability(actor, minimum=Role.VIEWER, scope=Scope.ARCH_READ)


def require_write(actor: ActorContext) -> None:
    require_capability(actor, minimum=Role.ENGINEER, scope=Scope.ARCH_WRITE)


def require_admin(actor: ActorContext) -> None:
    require_capability(actor, minimum=Role.ADMIN, scope=Scope.ADMIN)


def ensure_project_visible(actor: ActorContext, project: Project) -> None:
    """A token pinned to specific projects cannot see the others — 404, never 403."""
    if actor.project_ids is not None and project.id not in actor.project_ids:
        raise NotFoundError("Project not found", code=ERROR_PROJECT_NOT_FOUND)


def ensure_org_wide(actor: ActorContext) -> None:
    """A token restricted to certain projects may not create new ones."""
    if actor.project_ids is not None:
        raise ForbiddenError("This token is restricted to specific projects", code=ERROR_SCOPE_REQUIRED)


def ensure_active(archived_at: datetime | None, *, what: str) -> None:
    """Archived resources stay readable but stop accepting metadata writes."""
    if archived_at is not None:
        raise ConflictError(f"This {what} is archived", code=ERROR_ARCHIVED)


def user_id_of(actor: ActorContext) -> UUID | None:
    """The user behind the actor, or ``None`` for a token/agent (``created_by`` stays null)."""
    if actor.actor.type != ActorType.USER:
        return None
    try:
        return decode(actor.actor.id, IdPrefix.USER)
    except ValueError:  # not every user-shaped actor id is a usr_ id
        return None

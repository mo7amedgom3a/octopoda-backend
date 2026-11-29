"""Authorization rules for warehouse use cases.

Two caller kinds, two axes (the P1 convention):

- a **person** carries a membership role → ``role_at_least``;
- an **API token** carries no role, only scopes → ``ActorContext.has_scope``.

Warehouse adds one rule of its own: proposals are decided by people, so *any* token — including a
``personal`` one, which identity maps to ``ActorType.USER`` — is refused at accept/reject time.
"""

from uuid import UUID

from app.core.errors import ConflictError, ForbiddenError, NotFoundError
from app.core.ids import IdPrefix, decode
from app.modules.warehouse.domain.change_set import codes
from app.shared.authz import ActorContext, Role, Scope, role_at_least
from app.shared.vocabulary import ActorType


def require_capability(actor: ActorContext, *, minimum: Role, scope: Scope) -> None:
    """A person needs the role; a token needs the scope. Neither satisfies the other."""
    if actor.role is not None:
        if not role_at_least(actor.role, minimum):
            raise ForbiddenError(
                f"This action requires the {minimum.value} role or higher",
                code=codes.ERROR_FORBIDDEN,
            )
        return
    if not actor.has_scope(scope):
        raise ForbiddenError(
            f"This action requires the {scope.value} scope",
            code=codes.ERROR_FORBIDDEN,
        )


def require_read(actor: ActorContext) -> None:
    require_capability(actor, minimum=Role.VIEWER, scope=Scope.ARCH_READ)


def require_write(actor: ActorContext) -> None:
    require_capability(actor, minimum=Role.ENGINEER, scope=Scope.ARCH_WRITE)


def require_propose(actor: ActorContext) -> None:
    """Proposals are the machine write path: ``arch:propose`` is enough for a token."""
    if actor.role is not None:
        if not role_at_least(actor.role, Role.ENGINEER):
            raise ForbiddenError(
                "This action requires the engineer role or higher",
                code=codes.ERROR_FORBIDDEN,
            )
        return
    if not actor.has_scope(Scope.ARCH_PROPOSE):
        raise ForbiddenError(
            "This action requires the arch:propose scope",
            code=codes.ERROR_FORBIDDEN,
        )


def ensure_person(actor: ActorContext) -> None:
    """Accept/reject are human decisions. A JWT caller has no token; every token is a machine."""
    if actor.token_id is not None or actor.actor.type != ActorType.USER:
        raise ForbiddenError(
            "Proposals are decided by people, not API tokens",
            code=codes.ERROR_FORBIDDEN,
        )


def ensure_project_visible(actor: ActorContext, project_id: object) -> None:
    """A token pinned to specific projects cannot see the others — 404, never 403 (WH10)."""
    if actor.project_ids is not None and project_id not in actor.project_ids:
        raise NotFoundError("Architecture not found", code=codes.ERROR_NOT_FOUND)


def ensure_active(archived: bool) -> None:
    """An archived architecture stays readable but rejects graph writes."""
    if archived:
        raise ConflictError("This architecture is archived", code=codes.ERROR_ARCHIVED)


def require_person_writer(actor: ActorContext) -> None:
    """Both rules, in the order a reviewer expects: person first, then level."""
    ensure_person(actor)
    require_write(actor)


def user_id_of(actor: ActorContext) -> UUID | None:
    """The user behind the actor, or ``None`` for a token/agent (``decided_by`` stays null)."""
    if actor.actor.type != ActorType.USER:
        return None
    try:
        return decode(actor.actor.id, IdPrefix.USER)
    except ValueError:  # a user-shaped actor id that is not a usr_ id
        return None

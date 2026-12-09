"""Git integration authorization, codes and pure input rules.

Binding a repository is configuration (admin, or a token with ``admin``); starting a sync is a
write-shaped action (engineer, or ``arch:write``/``arch:propose``) — it only ever *proposes*;
reading bindings, syncs and the comment is a project read.
"""

from collections.abc import Sequence

from app.core.errors import ForbiddenError, NotFoundError, OctopodaError
from app.shared.authz import ActorContext, Role, Scope, role_at_least

ERROR_FORBIDDEN = "OCTO_GIT_403_FORBIDDEN"
ERROR_NOT_FOUND = "OCTO_GIT_404_NOT_FOUND"
ERROR_CONFLICT = "OCTO_GIT_409_ALREADY_BOUND"
ERROR_INVALID = "OCTO_GIT_422_INVALID"
ERROR_IDEMPOTENCY = "OCTO_GIT_409_IDEMPOTENCY_MISMATCH"
ERROR_INSTALLATION = "OCTO_GIT_422_INSTALLATION"
ERROR_INSTALLATION_CLAIMED = "OCTO_GIT_409_INSTALLATION_CLAIMED"
ERROR_NOT_CONFIGURED = "OCTO_GIT_503_NOT_CONFIGURED"
ERROR_GITHUB = "OCTO_GIT_502_GITHUB"

MAX_ROOTS = 20
MAX_BRANCHES = 20
MAX_BRANCH_LENGTH = 200
ROOT_EVERYTHING = "."

#: Letters, digits and the few separators a branch name needs — plus the two glob characters the
#: binding accepts. Deliberately narrower than Git so a pattern can never smuggle shell syntax.
_BRANCH_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-/*?")


class InvalidGitRequestError(OctopodaError):
    status_code = 422
    code = ERROR_INVALID


def _require(actor: ActorContext, role: Role, scopes: tuple[Scope, ...], action: str) -> None:
    if actor.role is not None:
        if not role_at_least(actor.role, role):
            raise ForbiddenError(f"{action} requires the {role.value} role", code=ERROR_FORBIDDEN)
        return
    if not any(actor.has_scope(scope) for scope in scopes):
        raise ForbiddenError(
            f"{action} requires one of: {', '.join(s.value for s in scopes)}", code=ERROR_FORBIDDEN
        )


def require_admin(actor: ActorContext) -> None:
    _require(actor, Role.ADMIN, (Scope.ADMIN,), "Binding a repository")


def require_sync(actor: ActorContext) -> None:
    _require(actor, Role.ENGINEER, (Scope.ARCH_WRITE, Scope.ARCH_PROPOSE), "Starting a repository sync")


def require_read(actor: ActorContext) -> None:
    _require(actor, Role.VIEWER, (Scope.ARCH_READ,), "Reading repository syncs")


def not_found(what: str) -> NotFoundError:
    return NotFoundError(f"{what} not found", code=ERROR_NOT_FOUND)


def clean_root(root_path: str) -> str:
    """A repo-relative folder: no absolute path, no ``..``, no backslash."""
    value = (root_path or ROOT_EVERYTHING).strip()
    if value.startswith("/"):
        raise InvalidGitRequestError("rootPath must stay inside the repository")
    root = value.strip("/") or ROOT_EVERYTHING
    if "\\" in root or root == ".." or root.startswith("../") or "/../" in f"/{root}/":
        raise InvalidGitRequestError("rootPath must stay inside the repository")
    return root


def clean_roots(roots: Sequence[str], *, primary: str) -> tuple[str, ...]:
    """The watched folders, normalized and deduplicated; the plan root is always one of them."""
    values = list(roots) or [primary]
    if len(values) > MAX_ROOTS:
        raise InvalidGitRequestError(f"at most {MAX_ROOTS} folders can be watched")
    cleaned: list[str] = []
    for item in values:
        root = clean_root(item)
        if root not in cleaned:
            cleaned.append(root)
    return tuple(cleaned)


def clean_branches(branches: Sequence[str], *, default: str) -> tuple[str, ...]:
    """The watched branches, normalized; ``*``/``?`` globs are allowed, nothing else exotic."""
    values = list(branches) or [default]
    if len(values) > MAX_BRANCHES:
        raise InvalidGitRequestError(f"at most {MAX_BRANCHES} branches can be watched")
    cleaned: list[str] = []
    for item in values:
        branch = (item or "").strip()
        if (
            not branch
            or len(branch) > MAX_BRANCH_LENGTH
            or branch.startswith(("/", "."))
            or branch.endswith(("/", "."))
            or ".." in branch
            or not set(branch) <= _BRANCH_CHARS
        ):
            raise InvalidGitRequestError(f"invalid branch pattern {item!r}")
        if branch not in cleaned:
            cleaned.append(branch)
    return tuple(cleaned)


__all__ = [
    "ERROR_CONFLICT",
    "ERROR_FORBIDDEN",
    "ERROR_GITHUB",
    "ERROR_IDEMPOTENCY",
    "ERROR_INSTALLATION",
    "ERROR_INSTALLATION_CLAIMED",
    "ERROR_INVALID",
    "ERROR_NOT_CONFIGURED",
    "ERROR_NOT_FOUND",
    "MAX_BRANCHES",
    "MAX_ROOTS",
    "InvalidGitRequestError",
    "clean_branches",
    "clean_root",
    "clean_roots",
    "not_found",
    "require_admin",
    "require_read",
    "require_sync",
]

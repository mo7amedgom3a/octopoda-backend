"""Unit tests for the shared role/scope vocabulary and the identity authorization rules."""

import pytest

from app.core.errors import ForbiddenError
from app.modules.identity.application.policy import ensure_scopes_within, require_role
from app.modules.identity.application.services import slugify
from app.shared.authz import (
    ActorContext,
    Role,
    Scope,
    has_scope,
    role_at_least,
    scopes_for_role,
)
from app.shared.vocabulary import ActorRef, ActorType

ALL_SCOPES = {scope.value for scope in Scope}


@pytest.mark.parametrize(
    ("role", "minimum", "allowed"),
    [
        (Role.OWNER, Role.OWNER, True),
        (Role.OWNER, Role.ADMIN, True),
        (Role.ADMIN, Role.ENGINEER, True),
        (Role.ENGINEER, Role.ENGINEER, True),
        (Role.ENGINEER, Role.ADMIN, False),
        (Role.VIEWER, Role.ENGINEER, False),
        (Role.VIEWER, Role.VIEWER, True),
        (None, Role.VIEWER, False),
        ("engineer", "admin", False),
        ("admin", "engineer", True),
    ],
)
def test_role_at_least(role: str | Role | None, minimum: str | Role, allowed: bool) -> None:
    assert role_at_least(role, minimum) is allowed


def test_role_scope_matrix() -> None:
    assert scopes_for_role(Role.OWNER) == ALL_SCOPES
    assert scopes_for_role(Role.ADMIN) == ALL_SCOPES
    engineer = scopes_for_role(Role.ENGINEER)
    assert Scope.ARCH_WRITE.value in engineer
    assert Scope.ARCH_READ.value in engineer
    assert Scope.ADMIN.value not in engineer
    assert Scope.BILLING_READ.value in engineer  # inherited from viewer
    viewer = scopes_for_role(Role.VIEWER)
    assert viewer == {"arch:read", "evidence:read", "template:read", "billing:read"}
    assert scopes_for_role(None) == frozenset()


def test_has_scope_accepts_enum_and_string() -> None:
    scopes = frozenset({"arch:read"})
    assert has_scope(scopes, Scope.ARCH_READ) is True
    assert has_scope(scopes, "arch:read") is True
    assert has_scope(scopes, Scope.ARCH_WRITE) is False


def _context(role: Role | None) -> ActorContext:
    return ActorContext(
        actor=ActorRef(type=ActorType.USER, id="usr_01ABC"),
        org_id=_ANY_UUID,
        org_slug="acme",
        role=role,
        scopes=scopes_for_role(role),
    )


from uuid import UUID  # noqa: E402 - constant only

_ANY_UUID = UUID("01a2223e-34b0-72dc-bada-d7546f3d1b2a")


def test_require_role() -> None:
    require_role(_context(Role.ADMIN), Role.ENGINEER)  # does not raise
    with pytest.raises(ForbiddenError):
        require_role(_context(Role.VIEWER), Role.ADMIN)
    assert _context(Role.ADMIN).has_scope(Scope.ARCH_WRITE)
    assert _context(Role.VIEWER).at_least(Role.VIEWER) is True


def test_scope_escalation_is_rejected() -> None:
    ensure_scopes_within(_context(Role.ADMIN), (Scope.ARCH_READ, Scope.RUNS_WRITE))
    with pytest.raises(ForbiddenError) as exc:
        ensure_scopes_within(_context(Role.ENGINEER), (Scope.ADMIN,))
    assert "exceed the caller's role" in str(exc.value)


def test_slugify() -> None:
    assert slugify("Globex Cloud") == "globex-cloud"
    assert slugify("  Acme  ") == "acme"
    assert slugify("!!!") == "org"
    assert len(slugify("x" * 200)) == 64

"""Authorization matrix for warehouse use cases: role, scope, token pinning, person-only rules."""

from uuid import UUID

import pytest

from app.core.errors import ConflictError, ForbiddenError, NotFoundError
from app.modules.warehouse.application import policy
from app.modules.warehouse.domain.change_set import codes
from app.shared.authz import ActorContext, Role, Scope
from app.shared.vocabulary import ActorRef, ActorType

ORG_ID = UUID("00000000-0000-0000-0000-000000000001")
PROJECT_ID = UUID("00000000-0000-0000-0000-000000000002")
OTHER_PROJECT_ID = UUID("00000000-0000-0000-0000-000000000003")


def _person(role: Role | None) -> ActorContext:
    return ActorContext(
        actor=ActorRef(type=ActorType.USER, id="usr_01M8KR8G5SE62RMRX0X5ZCNAD1"),
        org_id=ORG_ID,
        org_slug="acme",
        role=role,
        scopes=frozenset(),
    )


def _token(*scopes: Scope, project_ids: list[UUID] | None = None) -> ActorContext:
    return ActorContext(
        actor=ActorRef(type=ActorType.CI, id="tok_01M8KR8G5SE62RMRX0X5ZCNAD1", token_id=UUID(int=7)),
        org_id=ORG_ID,
        org_slug="acme",
        role=None,
        scopes=frozenset(scope.value for scope in scopes),
        project_ids=project_ids,
        token_id=UUID(int=7),
    )


# --- role / scope matrix -----------------------------------------------------------------------


def test_viewer_reads_but_cannot_write() -> None:
    viewer = _person(Role.VIEWER)
    policy.require_read(viewer)
    with pytest.raises(ForbiddenError) as caught:
        policy.require_write(viewer)
    assert caught.value.code == codes.ERROR_FORBIDDEN


def test_engineer_writes() -> None:
    policy.require_write(_person(Role.ENGINEER))


def test_admin_writes() -> None:
    policy.require_write(_person(Role.ADMIN))


def test_token_needs_the_scope_not_a_role() -> None:
    read_only = _token(Scope.ARCH_READ)
    policy.require_read(read_only)
    with pytest.raises(ForbiddenError):
        policy.require_write(read_only)


def test_token_with_arch_write_can_write() -> None:
    policy.require_write(_token(Scope.ARCH_WRITE))


def test_propose_accepts_arch_propose() -> None:
    policy.require_propose(_token(Scope.ARCH_PROPOSE, Scope.ARCH_READ))


def test_propose_rejects_a_read_only_token() -> None:
    with pytest.raises(ForbiddenError):
        policy.require_propose(_token(Scope.ARCH_READ))


def test_engineer_may_propose() -> None:
    policy.require_propose(_person(Role.ENGINEER))


def test_viewer_may_not_propose() -> None:
    with pytest.raises(ForbiddenError):
        policy.require_propose(_person(Role.VIEWER))


# --- person-only decisions ---------------------------------------------------------------------


def test_tokens_cannot_decide_proposals() -> None:
    with pytest.raises(ForbiddenError) as caught:
        policy.ensure_person(_token(Scope.ARCH_WRITE))
    assert caught.value.code == codes.ERROR_FORBIDDEN


def test_personal_tokens_are_still_tokens() -> None:
    """Identity maps ``personal`` tokens to ``ActorType.USER``; the token id is the real signal."""
    personal = ActorContext(
        actor=ActorRef(type=ActorType.USER, id="tok_01M8KR8G5SE62RMRX0X5ZCNAD1", token_id=UUID(int=7)),
        org_id=ORG_ID,
        org_slug="acme",
        role=Role.ENGINEER,
        scopes=frozenset(),
        token_id=UUID(int=7),
    )
    with pytest.raises(ForbiddenError):
        policy.ensure_person(personal)


def test_people_pass_the_person_check() -> None:
    policy.ensure_person(_person(Role.ENGINEER))


def test_person_writer_combines_both_rules() -> None:
    policy.require_person_writer(_person(Role.ENGINEER))
    with pytest.raises(ForbiddenError):
        policy.require_person_writer(_person(Role.VIEWER))
    with pytest.raises(ForbiddenError):
        policy.require_person_writer(_token(Scope.ARCH_WRITE))


# --- tenancy -----------------------------------------------------------------------------------


def test_pinned_token_cannot_see_another_project() -> None:
    pinned = _token(Scope.ARCH_READ, project_ids=[PROJECT_ID])
    policy.ensure_project_visible(pinned, PROJECT_ID)
    with pytest.raises(NotFoundError) as caught:
        policy.ensure_project_visible(pinned, OTHER_PROJECT_ID)
    assert caught.value.code == codes.ERROR_NOT_FOUND


def test_unpinned_caller_sees_every_project() -> None:
    policy.ensure_project_visible(_person(Role.OWNER), OTHER_PROJECT_ID)


def test_archived_architecture_rejects_writes() -> None:
    policy.ensure_active(False)
    with pytest.raises(ConflictError) as caught:
        policy.ensure_active(True)
    assert caught.value.code == codes.ERROR_ARCHIVED


# --- actor id ----------------------------------------------------------------------------------


def test_user_id_is_decoded_for_people() -> None:
    assert policy.user_id_of(_person(Role.ENGINEER)) is not None


def test_token_has_no_user_id() -> None:
    assert policy.user_id_of(_token(Scope.ARCH_WRITE)) is None

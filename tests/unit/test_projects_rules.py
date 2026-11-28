"""Unit rules for the projects module: slugs, cursors, pagination and the role/scope matrix.

The service is exercised with in-memory repositories and a fake session, so these tests need no
Postgres. The database behaviour (unique indexes, keyset SQL) is covered by the integration suite.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, ForbiddenError, NotFoundError, OctopodaError
from app.core.ids import IdPrefix, encode
from app.modules.projects.api.schemas import UpdateArchitectureIn, UpdateProjectIn
from app.modules.projects.application.dto import ArchitecturePage, ProjectPage
from app.modules.projects.application.services import DEFAULT_REGION, ProjectsService
from app.modules.projects.domain.entities import Architecture, Project
from app.modules.projects.domain.repositories import ArchitectureFilter, ProjectFilter
from app.modules.projects.domain.value_objects import Environment
from app.shared.authz import ActorContext, Role
from app.shared.pagination import (
    MAX_LIMIT,
    clamp_limit,
    decode_cursor,
    encode_cursor,
)
from app.shared.vocabulary import ActorRef, ActorType, Provider

# --- fakes -----------------------------------------------------------------------------------


class FakeSession:
    """Only the savepoint the service opens around an insert."""

    @asynccontextmanager
    async def begin_nested(self) -> AsyncIterator[None]:
        yield


class FakeProjectRepository:
    def __init__(self, existing: Project | None = None) -> None:
        self.existing = existing
        self.created: list[Project] = []
        self.updated: Project | None = None
        self.last_filter: ProjectFilter | None = None
        self.rows: list[Project] = []

    async def get(self, project_id: UUID) -> Project | None:
        return next((row for row in self.rows if row.id == project_id), None)

    async def get_by_slug(self, org_id: UUID, slug: str) -> Project | None:
        return self.existing if self.existing is not None and self.existing.slug == slug else None

    async def find(self, org_id: UUID, flt: ProjectFilter, *, after: Any, limit: int) -> list[Project]:
        self.last_filter = flt
        return self.rows[:limit]

    async def create(self, project: Project) -> Project:
        self.created.append(project)
        return project

    async def update(self, project: Project) -> Project:
        self.updated = project
        return project


class FakeArchitectureRepository:
    def __init__(self, existing: Architecture | None = None) -> None:
        self.existing = existing
        self.created: list[Architecture] = []
        self.updated: Architecture | None = None
        self.rows: list[Architecture] = []

    async def get(self, architecture_id: UUID) -> Architecture | None:
        return next((row for row in self.rows if row.id == architecture_id), None)

    async def get_by_slug(self, project_id: UUID, slug: str) -> Architecture | None:
        return self.existing if self.existing is not None and self.existing.slug == slug else None

    async def find(
        self, project_id: UUID, flt: ArchitectureFilter, *, after: Any, limit: int
    ) -> list[Architecture]:
        return self.rows[:limit]

    async def create(self, architecture: Architecture) -> Architecture:
        self.created.append(architecture)
        return architecture

    async def update(self, architecture: Architecture) -> Architecture:
        self.updated = architecture
        return architecture


def _service(
    projects: FakeProjectRepository | None = None,
    architectures: FakeArchitectureRepository | None = None,
) -> tuple[ProjectsService, FakeProjectRepository, FakeArchitectureRepository]:
    project_repo = projects or FakeProjectRepository()
    architecture_repo = architectures or FakeArchitectureRepository()
    service = ProjectsService(
        cast(AsyncSession, FakeSession()),
        projects=project_repo,
        architectures=architecture_repo,
    )
    return service, project_repo, architecture_repo


def _actor(
    role: Role | None = Role.OWNER,
    *,
    scopes: frozenset[str] = frozenset(),
    project_ids: list[UUID] | None = None,
    actor_type: ActorType = ActorType.USER,
) -> ActorContext:
    actor_id = (
        encode(IdPrefix.USER, uuid4()) if actor_type is ActorType.USER else "tok_01M8H6QVWVEE9B3NH3XMG7C0S6"
    )
    return ActorContext(
        actor=ActorRef(type=actor_type, id=actor_id),
        org_id=uuid4(),
        org_slug="acme",
        role=role,
        scopes=scopes,
        project_ids=project_ids,
    )


def _project(actor: ActorContext, *, slug: str = "orders") -> Project:
    return Project(org_id=actor.org_id, slug=slug, name="Orders")


def _architecture(project: Project) -> Architecture:
    return Architecture(
        org_id=project.org_id,
        project_id=project.id,
        slug="orders-api",
        name="orders-api",
        provider=Provider.AWS,
        region=DEFAULT_REGION,
        environment=Environment.PROD,
    )


# --- slugs -----------------------------------------------------------------------------------


async def test_create_project_derives_the_slug_and_cleans_the_name() -> None:
    service, projects, _ = _service()
    actor = _actor()

    project = await service.create_project(actor, name="  Orders Platform ", description="  ")

    assert project.slug == "orders-platform"
    assert project.name == "Orders Platform"
    assert project.description is None
    assert project.created_by is not None
    assert projects.created == [project]


async def test_create_project_rejects_a_duplicate_slug() -> None:
    actor = _actor()
    service, _, _ = _service(FakeProjectRepository(existing=_project(actor)))

    with pytest.raises(ConflictError) as raised:
        await service.create_project(actor, name="Orders")

    assert raised.value.code == "OCTO_PRJ_409_SLUG_TAKEN"


async def test_create_project_rejects_a_reserved_slug_prefix() -> None:
    service, _, _ = _service()

    with pytest.raises(OctopodaError) as raised:
        await service.create_project(_actor(), name="Orders", slug="prj_orders")

    assert raised.value.status_code == 422
    assert raised.value.paths == ["slug"]


async def test_create_project_rejects_a_name_without_alphanumerics() -> None:
    service, _, _ = _service()

    with pytest.raises(OctopodaError) as raised:
        await service.create_project(_actor(), name="!!!")

    assert raised.value.paths == ["name"]


# --- role and scope matrix -------------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.OWNER, Role.ADMIN, Role.ENGINEER])
async def test_write_roles_can_create_a_project(role: Role) -> None:
    service, _, _ = _service()
    assert await service.create_project(_actor(role), name="Orders")


async def test_viewer_cannot_create_a_project() -> None:
    service, _, _ = _service()

    with pytest.raises(ForbiddenError) as raised:
        await service.create_project(_actor(Role.VIEWER), name="Orders")

    assert raised.value.code == "OCTO_ID_403_ROLE_REQUIRED"


async def test_token_needs_the_write_scope() -> None:
    service, _, _ = _service()
    read_only = _actor(None, scopes=frozenset({"arch:read"}), actor_type=ActorType.CI)

    with pytest.raises(ForbiddenError) as raised:
        await service.create_project(read_only, name="Orders")

    assert raised.value.code == "OCTO_PRJ_403_SCOPE_REQUIRED"


async def test_token_with_the_write_scope_creates_without_a_creator() -> None:
    service, _, _ = _service()
    ci = _actor(None, scopes=frozenset({"arch:write"}), actor_type=ActorType.CI)

    project = await service.create_project(ci, name="Orders")

    assert project.created_by is None


async def test_project_scoped_token_cannot_create_a_project() -> None:
    service, _, _ = _service()
    pinned = _actor(None, scopes=frozenset({"arch:write"}), project_ids=[uuid4()], actor_type=ActorType.CI)

    with pytest.raises(ForbiddenError) as raised:
        await service.create_project(pinned, name="Orders")

    assert raised.value.code == "OCTO_PRJ_403_SCOPE_REQUIRED"


# --- archive rules ---------------------------------------------------------------------------


async def test_engineer_can_rename_but_not_archive() -> None:
    service, projects, _ = _service()
    actor = _actor(Role.ENGINEER, scopes=frozenset({"arch:write"}))
    project = _project(actor)

    renamed = await service.update_project(actor, project, name="Renamed")
    assert renamed.name == "Renamed"
    assert projects.updated is renamed

    with pytest.raises(ForbiddenError) as raised:
        await service.update_project(actor, project, archived=True)
    assert raised.value.code == "OCTO_ID_403_ROLE_REQUIRED"


async def test_admin_archives_and_restores() -> None:
    service, _, _ = _service()
    actor = _actor(Role.ADMIN, scopes=frozenset({"admin"}))
    project = _project(actor)

    archived = await service.update_project(actor, project, archived=True)
    assert archived.archived_at is not None

    restored = await service.update_project(actor, project, archived=False)
    assert restored.archived_at is None


async def test_metadata_update_on_an_archived_project_is_rejected() -> None:
    service, _, _ = _service()
    actor = _actor()
    project = _project(actor)
    project.archived_at = datetime.now(UTC)

    with pytest.raises(ConflictError) as raised:
        await service.update_project(actor, project, name="New name")

    assert raised.value.code == "OCTO_PRJ_409_ARCHIVED"


async def test_cannot_create_an_architecture_under_an_archived_project() -> None:
    service, _, _ = _service()
    actor = _actor()
    project = _project(actor)
    project.archived_at = datetime.now(UTC)

    with pytest.raises(ConflictError) as raised:
        await service.create_architecture(actor, project, name="orders-api")

    assert raised.value.code == "OCTO_PRJ_409_ARCHIVED"


# --- architecture defaults -------------------------------------------------------------------


async def test_architecture_defaults_to_aws_me_central_1_prod() -> None:
    service, _, architectures = _service()
    actor = _actor()

    architecture = await service.create_architecture(actor, _project(actor), name="orders-api")

    assert architecture.provider is Provider.AWS
    assert architecture.region == "me-central-1"
    assert architecture.environment is Environment.PROD
    assert architecture.org_id == actor.org_id
    assert architectures.created == [architecture]


async def test_unsupported_provider_is_rejected() -> None:
    service, _, _ = _service()

    with pytest.raises(OctopodaError) as raised:
        await service.create_architecture(
            _actor(), _project(_actor()), name="orders-api", provider=Provider.GCP
        )

    assert raised.value.status_code == 422
    assert raised.value.paths == ["provider"]


# --- tenancy and token allow-lists -----------------------------------------------------------


async def test_foreign_project_is_404_for_a_pinned_token() -> None:
    service, _, _ = _service()
    actor = _actor(None, scopes=frozenset({"arch:read"}), project_ids=[uuid4()])

    with pytest.raises(NotFoundError) as raised:
        await service.get_project(actor, _project(actor))

    assert raised.value.code == "OCTO_PRJ_404_NOT_FOUND"


async def test_list_filters_to_the_pinned_projects() -> None:
    service, projects, _ = _service()
    pinned = uuid4()
    actor = _actor(None, scopes=frozenset({"arch:read"}), project_ids=[pinned])

    page = await service.list_projects(actor, cursor=None, limit=10, include_archived=False)

    assert isinstance(page, ProjectPage)
    assert projects.last_filter is not None
    assert projects.last_filter.project_ids == (pinned,)


async def test_list_architectures_returns_a_page() -> None:
    service, _, architectures = _service()
    actor = _actor()
    project = _project(actor)
    architectures.rows = [_architecture(project)]

    page = await service.list_architectures(actor, project, cursor=None, limit=10, include_archived=False)

    assert isinstance(page, ArchitecturePage)
    assert [row.id for row in page.data] == [architectures.rows[0].id]
    assert page.next_cursor is None


# --- facade ----------------------------------------------------------------------------------


async def test_architecture_scope_resolves_the_tenant() -> None:
    actor = _actor()
    project = _project(actor)
    architecture = _architecture(project)
    projects, architectures = FakeProjectRepository(), FakeArchitectureRepository()
    projects.rows, architectures.rows = [project], [architecture]
    service, _, _ = _service(projects, architectures)

    scope = await service.get_architecture_scope(actor.org_id, architecture.id)

    assert scope is not None
    assert (scope.org_id, scope.project_id, scope.architecture_id) == (
        actor.org_id,
        project.id,
        architecture.id,
    )
    assert scope.provider is Provider.AWS
    assert scope.archived is False


async def test_architecture_scope_hides_other_tenants_and_unknown_ids() -> None:
    actor = _actor()
    project = _project(actor)
    architecture = _architecture(project)
    projects, architectures = FakeProjectRepository(), FakeArchitectureRepository()
    projects.rows, architectures.rows = [project], [architecture]
    service, _, _ = _service(projects, architectures)

    assert await service.get_architecture_scope(uuid4(), architecture.id) is None
    assert await service.get_architecture_scope(actor.org_id, uuid4()) is None


# --- cursors and pagination ------------------------------------------------------------------


def test_cursor_round_trip_keeps_microseconds_and_timezone() -> None:
    moment = datetime(2026, 11, 28, 13, 50, 28, 763575, tzinfo=UTC)
    encoded = encode_cursor(moment, "prj_01M8H6QVWVEE9B3NH3XMG7C0S6")

    decoded_moment, public_id = decode_cursor(encoded)

    assert decoded_moment == moment
    assert decoded_moment.microsecond == 763575
    assert public_id == "prj_01M8H6QVWVEE9B3NH3XMG7C0S6"


def test_cursor_treats_naive_times_as_utc() -> None:
    moment = datetime(2026, 11, 28, 13, 50, 28, 1)
    assert decode_cursor(encode_cursor(moment, "prj_x"))[0] == moment.replace(tzinfo=UTC)


def test_cursor_offsets_keep_the_same_instant() -> None:
    riyadh = datetime(2026, 11, 28, 16, 50, 28, 5, tzinfo=UTC) + timedelta(hours=0)
    assert decode_cursor(encode_cursor(riyadh, "prj_x"))[0] == riyadh


@pytest.mark.parametrize("cursor", ["", "123", "abc:prj_x", "123:", ":prj_x", "1_000:prj_x"])
def test_malformed_cursors_are_rejected(cursor: str) -> None:
    with pytest.raises(ValueError, match="Malformed cursor"):
        decode_cursor(cursor)


def test_clamp_limit_bounds_the_page_size() -> None:
    assert clamp_limit(None) == 50
    assert clamp_limit(0) == 1
    assert clamp_limit(7) == 7
    assert clamp_limit(10_000) == MAX_LIMIT


# --- request schemas -------------------------------------------------------------------------


def test_patch_schemas_require_exactly_one_action() -> None:
    with pytest.raises(ValidationError):
        UpdateProjectIn()
    with pytest.raises(ValidationError):
        UpdateProjectIn(name="x", archived=True)
    with pytest.raises(ValidationError):
        UpdateArchitectureIn(environment=Environment.STAGING, archived=False)

    assert UpdateProjectIn(archived=False).archived is False
    assert UpdateArchitectureIn(environment=Environment.STAGING).environment is Environment.STAGING


def test_patch_schemas_forbid_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        UpdateArchitectureIn.model_validate({"provider": "aws"})

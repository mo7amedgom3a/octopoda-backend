"""Projects use cases: projects and the architectures that live under them.

One public method per use case. No ``commit`` here: the API layer owns the transaction boundary
(``app.core.db.unit_of_work.get_write_session``), so a failed request leaves nothing behind.

Security rules encoded in this file:

- read = viewer / ``arch:read``; metadata writes = engineer / ``arch:write``;
  archive and restore = admin / ``admin``;
- an archived resource stays readable but rejects metadata writes with a 409;
- a token pinned to specific projects cannot see, create or touch the others (404, never 403).
"""

import re
from datetime import datetime
from typing import Protocol
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, NotFoundError, OctopodaError
from app.core.ids import IdPrefix, decode, encode
from app.modules.projects.application import policy
from app.modules.projects.application.dto import (
    ArchitecturePage,
    ArchitectureWithProject,
    ProjectPage,
)
from app.modules.projects.domain.entities import Architecture, Project
from app.modules.projects.domain.repositories import (
    ArchitectureFilter,
    ArchitectureRepository,
    ProjectFilter,
    ProjectRepository,
)
from app.modules.projects.domain.value_objects import Environment
from app.modules.projects.ports.inbound import ArchitectureScopeDTO
from app.shared.authz import ActorContext
from app.shared.clock import utcnow
from app.shared.pagination import CursorKey, clamp_limit, decode_cursor, encode_cursor
from app.shared.slug import MAX_SLUG_LENGTH, slugify
from app.shared.vocabulary import Provider

#: Default deployment region for a new architecture (P8). Region is per-architecture, not per-org,
#: until identity exposes ``settings.default_region``; this constant is the documented stopgap.
DEFAULT_REGION = "me-central-1"

#: The catalog, warehouse and dsl only understand AWS; anything else is rejected before it is stored.
SUPPORTED_PROVIDERS = frozenset({Provider.AWS})

ERROR_SLUG_TAKEN = "OCTO_PRJ_409_SLUG_TAKEN"
ERROR_VALIDATION = "OCTO_VALIDATION_FAILED"

_RESERVED_SLUG_PREFIXES = ("prj_", "arc_")
_SLUG_PATTERN = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")


class ProjectsService:
    """Repositories are injected by the composition root (``app/api/deps.py``).

    The application layer must not import infrastructure (enforced by ``lint-imports``); it only
    depends on the repository Protocols and on the SQLAlchemy session for savepoints.
    """

    def __init__(
        self,
        session: AsyncSession,
        *,
        projects: ProjectRepository,
        architectures: ArchitectureRepository,
    ) -> None:
        self._session = session
        self._projects = projects
        self._architectures = architectures

    # --- lookups used by the composition root ------------------------------------------------

    async def find_project(self, project_id: UUID) -> Project | None:
        """Tenancy-free lookup: the caller resolves the org before anything is returned."""
        return await self._projects.get(project_id)

    async def load_architecture(self, architecture_id: UUID) -> ArchitectureWithProject | None:
        """Architecture plus its project, or ``None`` when either row is missing or inconsistent."""
        architecture = await self._architectures.get(architecture_id)
        if architecture is None:
            return None
        project = await self._projects.get(architecture.project_id)
        if project is None or project.org_id != architecture.org_id:
            return None
        return ArchitectureWithProject(architecture=architecture, project=project)

    # --- projects ---------------------------------------------------------------------------

    async def get_project(self, actor: ActorContext, project: Project) -> Project:
        policy.require_read(actor)
        policy.ensure_project_visible(actor, project)
        return project

    async def list_projects(
        self,
        actor: ActorContext,
        *,
        cursor: str | None,
        limit: int,
        include_archived: bool,
    ) -> ProjectPage:
        policy.require_read(actor)
        page_size = clamp_limit(limit)
        rows = await self._projects.find(
            actor.org_id,
            ProjectFilter(
                include_archived=include_archived,
                project_ids=tuple(actor.project_ids) if actor.project_ids is not None else None,
            ),
            after=_cursor_key(cursor, IdPrefix.PROJECT),
            limit=page_size + 1,
        )
        return ProjectPage(*_split_page(rows, page_size, IdPrefix.PROJECT))

    async def create_project(
        self,
        actor: ActorContext,
        *,
        name: str,
        slug: str | None = None,
        description: str | None = None,
    ) -> Project:
        policy.require_write(actor)
        policy.ensure_org_wide(actor)
        candidate = _resolve_slug(name, slug)
        if await self._projects.get_by_slug(actor.org_id, candidate) is not None:
            raise ConflictError(f"Slug {candidate!r} is taken", code=ERROR_SLUG_TAKEN)
        project = Project(
            org_id=actor.org_id,
            slug=candidate,
            name=_clean_name(name),
            description=_clean_description(description),
            created_by=policy.user_id_of(actor),
        )
        try:
            async with self._session.begin_nested():
                await self._projects.create(project)
        except IntegrityError as exc:
            # Two creates raced past the pre-check; the unique index is the source of truth.
            raise ConflictError(f"Slug {candidate!r} is taken", code=ERROR_SLUG_TAKEN) from exc
        return project

    async def update_project(
        self,
        actor: ActorContext,
        project: Project,
        *,
        name: str | None = None,
        description: str | None = None,
        archived: bool | None = None,
    ) -> Project:
        policy.ensure_project_visible(actor, project)
        if archived is not None:
            policy.require_admin(actor)
            project.archived_at = utcnow() if archived else None
        else:
            policy.require_write(actor)
            policy.ensure_active(project.archived_at, what="project")
            if name is not None:
                project.name = _clean_name(name)
            if description is not None:
                project.description = _clean_description(description)
        project.updated_at = utcnow()
        return await self._projects.update(project)

    # --- architectures ----------------------------------------------------------------------

    async def get_architecture(
        self, actor: ActorContext, project: Project, architecture: Architecture
    ) -> Architecture:
        policy.require_read(actor)
        policy.ensure_project_visible(actor, project)
        if architecture.project_id != project.id:
            raise NotFoundError("Architecture not found", code=policy.ERROR_ARCHITECTURE_NOT_FOUND)
        return architecture

    async def list_architectures(
        self,
        actor: ActorContext,
        project: Project,
        *,
        cursor: str | None,
        limit: int,
        include_archived: bool,
    ) -> ArchitecturePage:
        policy.require_read(actor)
        policy.ensure_project_visible(actor, project)
        page_size = clamp_limit(limit)
        rows = await self._architectures.find(
            project.id,
            ArchitectureFilter(include_archived=include_archived),
            after=_cursor_key(cursor, IdPrefix.ARCHITECTURE),
            limit=page_size + 1,
        )
        return ArchitecturePage(*_split_page(rows, page_size, IdPrefix.ARCHITECTURE))

    async def create_architecture(
        self,
        actor: ActorContext,
        project: Project,
        *,
        name: str,
        slug: str | None = None,
        provider: Provider = Provider.AWS,
        region: str | None = None,
        environment: Environment = Environment.PROD,
        description: str | None = None,
    ) -> Architecture:
        policy.require_write(actor)
        policy.ensure_project_visible(actor, project)
        policy.ensure_active(project.archived_at, what="project")
        if provider not in SUPPORTED_PROVIDERS:
            raise _validation(f"Provider {provider.value!r} is not supported yet", "provider")
        candidate = _resolve_slug(name, slug)
        if await self._architectures.get_by_slug(project.id, candidate) is not None:
            raise ConflictError(f"Slug {candidate!r} is taken", code=ERROR_SLUG_TAKEN)
        architecture = Architecture(
            org_id=project.org_id,
            project_id=project.id,
            slug=candidate,
            name=_clean_name(name),
            provider=provider,
            region=(region or "").strip() or DEFAULT_REGION,
            environment=environment,
            description=_clean_description(description),
            created_by=policy.user_id_of(actor),
        )
        try:
            async with self._session.begin_nested():
                await self._architectures.create(architecture)
        except IntegrityError as exc:
            raise ConflictError(f"Slug {candidate!r} is taken", code=ERROR_SLUG_TAKEN) from exc
        return architecture

    async def update_architecture(
        self,
        actor: ActorContext,
        project: Project,
        architecture: Architecture,
        *,
        name: str | None = None,
        description: str | None = None,
        environment: Environment | None = None,
        archived: bool | None = None,
    ) -> Architecture:
        policy.ensure_project_visible(actor, project)
        policy.ensure_active(project.archived_at, what="project")
        if archived is not None:
            policy.require_admin(actor)
            architecture.archived_at = utcnow() if archived else None
        else:
            policy.require_write(actor)
            policy.ensure_active(architecture.archived_at, what="architecture")
            if name is not None:
                architecture.name = _clean_name(name)
            if description is not None:
                architecture.description = _clean_description(description)
            if environment is not None:
                architecture.environment = environment
        architecture.updated_at = utcnow()
        return await self._architectures.update(architecture)

    # --- cross-module facade ----------------------------------------------------------------

    async def get_architecture_scope(
        self, org_id: UUID, architecture_id: UUID
    ) -> ArchitectureScopeDTO | None:
        """Resolve ``{org, project, architecture}`` for another module; ``None`` means "not yours"."""
        architecture = await self._architectures.get(architecture_id)
        if architecture is None or architecture.org_id != org_id:
            return None
        project = await self._projects.get(architecture.project_id)
        if project is None or project.org_id != org_id:
            return None
        return ArchitectureScopeDTO(
            org_id=org_id,
            project_id=project.id,
            architecture_id=architecture.id,
            provider=architecture.provider,
            region=architecture.region,
            environment=architecture.environment,
            archived=architecture.archived_at is not None,
        )


# --- helpers ---------------------------------------------------------------------------------


class _Pageable(Protocol):
    """Anything with the ordering key a keyset cursor needs."""

    id: UUID
    created_at: datetime


def _split_page[T: _Pageable](rows: list[T], page_size: int, prefix: IdPrefix) -> tuple[list[T], str | None]:
    """Trim the ``limit + 1`` probe row and encode the cursor from the last row returned."""
    page, has_more = rows[:page_size], len(rows) > page_size
    if not has_more or not page:
        return page, None
    last = page[-1]
    return page, encode_cursor(last.created_at, encode(prefix, last.id))


def _cursor_key(cursor: str | None, prefix: IdPrefix) -> CursorKey | None:
    if cursor is None:
        return None
    try:
        created_at, public_id = decode_cursor(cursor)
        return created_at, decode(public_id, prefix)
    except ValueError as exc:
        raise _validation("Malformed cursor", "cursor") from exc


def _resolve_slug(name: str, explicit: str | None) -> str:
    """Explicit slug wins; otherwise derive one. Both are validated here, not only at the edge."""
    if explicit is None:
        candidate = slugify(name)
        if not candidate:
            raise _validation("Name must contain at least one letter or digit", "name")
    else:
        candidate = explicit.strip().lower()
        if not _SLUG_PATTERN.match(candidate) or len(candidate) > MAX_SLUG_LENGTH:
            raise _validation("Slug may only contain lowercase letters, digits and dashes", "slug")
    if candidate.startswith(_RESERVED_SLUG_PREFIXES):
        raise _validation(f"Slug {candidate!r} uses a reserved prefix", "slug")
    return candidate


def _clean_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        raise _validation("Name cannot be blank", "name")
    return cleaned


def _clean_description(description: str | None) -> str | None:
    """``None``/blank clears the description; any other value is stored stripped."""
    if description is None:
        return None
    return description.strip() or None


def _validation(message: str, *paths: str) -> OctopodaError:
    return OctopodaError(message, code=ERROR_VALIDATION, status_code=422, paths=list(paths))

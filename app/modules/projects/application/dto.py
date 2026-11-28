"""Data transfer objects returned by projects use cases.

Plain dataclasses, not the storage model: the API layer turns them into response schemas and other
modules only ever see :class:`~app.modules.projects.ports.inbound.ArchitectureScopeDTO`.
"""

from dataclasses import dataclass

from app.modules.projects.domain.entities import Architecture, Project


@dataclass(frozen=True, slots=True)
class ProjectPage:
    data: list[Project]
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class ArchitecturePage:
    data: list[Architecture]
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class ArchitectureWithProject:
    """An architecture plus its project, resolved without a tenant check.

    The composition root uses this to resolve ``{architecture}`` in a flat path before it knows
    which organization to check the caller against.
    """

    architecture: Architecture
    project: Project

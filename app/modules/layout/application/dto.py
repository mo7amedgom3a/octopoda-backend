"""Data transfer objects returned by layout use cases."""

from dataclasses import dataclass
from uuid import UUID

from app.modules.layout.domain.entities import LayoutDocument


@dataclass(frozen=True, slots=True)
class LayoutScope:
    org_id: UUID
    project_id: UUID
    architecture_id: UUID


@dataclass(frozen=True, slots=True)
class LayoutView:
    """A layout for reading: the caller's own row when it exists, else the shared one."""

    document: LayoutDocument
    shared: bool

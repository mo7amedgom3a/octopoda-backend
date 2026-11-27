"""Projects entities: projects, architectures and their deployment targets.

The architecture row holds metadata only. The graph belongs to ``warehouse``; the version history
belongs to ``versions`` (no ``head_version_id`` here, to avoid dual writes — D3).
"""

from datetime import datetime
from uuid import UUID

from pydantic import Field

from app.modules.projects.domain.value_objects import Environment, ScopeLevel
from app.shared.clock import utcnow
from app.shared.entity import Entity
from app.shared.vocabulary import Provider


class Project(Entity):
    org_id: UUID
    slug: str
    name: str
    description: str | None = None
    created_by: UUID | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    archived_at: datetime | None = None


class Architecture(Entity):
    org_id: UUID
    project_id: UUID
    slug: str
    name: str
    provider: Provider = Provider.AWS
    region: str
    environment: Environment = Environment.PROD
    description: str | None = None
    created_by: UUID | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    archived_at: datetime | None = None


class ArchitectureTarget(Entity):
    """Where an architecture deploys; one row per cloud so one design can span clouds."""

    org_id: UUID
    architecture_id: UUID
    provider: Provider
    scope_level: ScopeLevel
    scope_alias: str  # a label, never a real account id or credential (I9)
    default_region: str
    provider_schema_version: str | None = None  # e.g. 'hashicorp/aws 5.72.0'
    created_at: datetime = Field(default_factory=utcnow)

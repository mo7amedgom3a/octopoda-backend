"""Pydantic request/response schemas (API contract, exported to OpenAPI).

camelCase at the edge, snake_case inside. Input models **forbid** unknown fields, so a client that
sends ``provider`` to ``PATCH /v1/architectures/{a}`` gets a 422 instead of a silent no-op
(provider/region are create-only — P5).

``description`` uses ``""`` to clear: an omitted field means "unchanged" while an empty string is
an explicit value, which keeps ``PATCH`` a single, unambiguous operation.
"""

from datetime import datetime
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

from app.modules.projects.domain.value_objects import Environment
from app.shared.vocabulary import Provider

MAX_NAME = 120
MAX_DESCRIPTION = 2000

#: Two characters minimum, no trailing dash; a user-supplied slug is normalised to lowercase.
SLUG_PATTERN = r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$"
#: Loose on purpose: a new AWS region must not require a code change to be accepted.
REGION_PATTERN = r"^[a-z0-9][a-z0-9-]{1,31}$"


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class ApiInput(ApiModel):
    """Request body: unknown keys are a client bug, not something to ignore."""

    model_config = ConfigDict(extra="forbid")


# --- responses -------------------------------------------------------------------------------


class ProjectOut(ApiModel):
    id: str  # prj_...
    org_id: str  # org_...
    slug: str
    name: str
    description: str | None = None
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ProjectPageOut(ApiModel):
    data: list[ProjectOut]
    next_cursor: str | None = None


class ArchitectureOut(ApiModel):
    id: str  # arc_...
    project_id: str  # prj_...
    slug: str
    name: str
    provider: Provider
    region: str
    environment: Environment
    description: str | None = None
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ArchitecturePageOut(ApiModel):
    data: list[ArchitectureOut]
    next_cursor: str | None = None


# --- requests --------------------------------------------------------------------------------


class CreateProjectIn(ApiInput):
    name: str = Field(min_length=1, max_length=MAX_NAME)
    slug: str | None = Field(default=None, min_length=2, max_length=64, pattern=SLUG_PATTERN)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION)


class UpdateProjectIn(ApiInput):
    name: str | None = Field(default=None, min_length=1, max_length=MAX_NAME)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION)
    archived: bool | None = None

    @model_validator(mode="after")
    def _one_action_per_request(self) -> Self:
        if self.name is None and self.description is None and self.archived is None:
            raise ValueError("Provide at least one of name, description or archived")
        if self.archived is not None and (self.name is not None or self.description is not None):
            raise ValueError("archived cannot be combined with other changes")
        return self


class CreateArchitectureIn(ApiInput):
    name: str = Field(min_length=1, max_length=MAX_NAME)
    slug: str | None = Field(default=None, min_length=2, max_length=64, pattern=SLUG_PATTERN)
    provider: Provider = Provider.AWS
    region: str | None = Field(default=None, min_length=2, max_length=32, pattern=REGION_PATTERN)
    environment: Environment = Environment.PROD
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION)


class UpdateArchitectureIn(ApiInput):
    name: str | None = Field(default=None, min_length=1, max_length=MAX_NAME)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION)
    environment: Environment | None = None
    archived: bool | None = None

    @model_validator(mode="after")
    def _one_action_per_request(self) -> Self:
        fields = (self.name, self.description, self.environment, self.archived)
        if all(value is None for value in fields):
            raise ValueError("Provide at least one of name, description, environment or archived")
        if self.archived is not None and any(
            value is not None for value in (self.name, self.description, self.environment)
        ):
            raise ValueError("archived cannot be combined with other changes")
        return self

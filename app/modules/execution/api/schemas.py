"""Pydantic request/response schemas for sandbox workspaces (camelCase at the edge)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.modules.execution.domain.value_objects import Profile


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class CreateWorkspaceIn(ApiModel):
    profile: Profile = Profile.SMALL
    # The scanner image is internal to evidence; users choose only the interactive images.
    image: Literal["base", "terraform"] = Field(
        default="terraform", description="Allowlisted sandbox image key"
    )
    ttl_minutes: int | None = Field(default=None, ge=5, le=480, description="Auto-delete after (default 60)")


class WorkspaceErrorOut(ApiModel):
    code: str
    message: str


class WorkspaceOut(ApiModel):
    id: str
    project_id: str
    status: str
    profile: str
    image: str
    runtime: str | None = None
    node_id: str | None = None
    error: WorkspaceErrorOut | None = None
    created_at: datetime
    updated_at: datetime
    ready_at: datetime | None = None
    expires_at: datetime
    deleted_at: datetime | None = None


class WorkspaceListOut(ApiModel):
    items: list[WorkspaceOut]


class TerminalTicketOut(ApiModel):
    ticket: str = Field(description="Single-use, short-lived; send as WebSocket subprotocol `ticket.<value>`")
    workspace_id: str
    path: str = Field(description="Gateway WebSocket path on the API origin")
    url: str | None = Field(default=None, description="Absolute wss:// URL when configured")
    protocol: str
    expires_at: datetime
    ttl_seconds: int

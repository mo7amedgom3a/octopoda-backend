"""Versions entities: immutable versions, their evidence references and shareable links.

A version freezes graph + layout copy + evidence refs + decision record (08 §3.6). Restoring a
version creates a ``restore`` change set; a version is never edited.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import Field

from app.modules.versions.domain.value_objects import DecisionRecord, VersionManifest, VersionStatus
from app.shared.clock import utcnow
from app.shared.entity import Entity, Record
from app.shared.vocabulary import ActorRef


class Version(Entity):
    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    seq: int  # 1, 2, 3 … per architecture
    label: str  # 'v1.4'
    parent_version_id: UUID | None = None
    change_set_id: UUID | None = None
    graph_revision: int
    status: VersionStatus = VersionStatus.CREATING
    message: str
    decision_record: DecisionRecord | None = None
    manifest: VersionManifest = Field(default_factory=VersionManifest)
    graph_hash: str  # sha256 hex of the canonical graph
    schema_version: str
    snapshot_uri: str | None = None  # s3://… compressed graph for fast export
    layout: dict[str, Any] | None = None  # copy of the shared layout, for reproducibility
    source_commit: str | None = None  # GI-4
    created_by: ActorRef
    created_at: datetime = Field(default_factory=utcnow)


class VersionEvidence(Record):
    """Evidence frozen with a version (append-only link)."""

    version_id: UUID
    evidence_id: UUID
    org_id: UUID
    created_at: datetime = Field(default_factory=utcnow)


class ShareLink(Entity):
    """Read-only link to a version with expiry (RE-1). Expired → 410."""

    org_id: UUID
    architecture_id: UUID
    version_id: UUID
    token_hash: str
    expires_at: datetime
    created_by: UUID
    revoked_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)

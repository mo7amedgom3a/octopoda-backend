"""Versions value objects."""

from enum import StrEnum
from uuid import UUID

from app.shared.entity import Document


class VersionStatus(StrEnum):
    """``creating`` until the snapshot is written and the row is committed (decision D4)."""

    CREATING = "creating"
    READY = "ready"
    FAILED = "failed"


class VersionManifest(Document):
    """The graph as pointers to immutable revisions: {componentId: revisionId}."""

    components: dict[UUID, UUID] = {}
    connections: dict[UUID, UUID] = {}


class DecisionRecord(Document):
    summary: str
    rationale: str | None = None
    approved_by: str | None = None
    resolutions: list[dict[str, str]] = []  # conflict resolutions recorded with the version

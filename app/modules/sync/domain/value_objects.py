"""Sync value objects: adapter contract vocabulary (08 §5)."""

from enum import StrEnum
from typing import Any

from app.shared.entity import Document
from app.shared.vocabulary import Authority


class Direction(StrEnum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"
    BIDIRECTIONAL = "bidirectional"


class WriteMode(StrEnum):
    DIRECT = "direct"
    PROPOSE = "propose"
    APPEND = "append"
    RENDER = "render"


class ConflictPolicy(StrEnum):
    PROPOSE_ONLY = "propose_only"
    AUTO_APPLY_IF_CLEAN = "auto_apply_if_clean"
    APPEND_ONLY = "append_only"
    LWW = "lww"


class FailureBehavior(StrEnum):
    RETRY_THEN_QUARANTINE = "retry_then_quarantine"
    RETRY_THEN_SKIP = "retry_then_skip"
    QUARANTINE = "quarantine"
    REJECT = "reject"


class HealthStatus(StrEnum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    STALE = "stale"
    ERROR = "error"


class AttemptStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    DUPLICATE = "duplicate"


class QuarantineStatus(StrEnum):
    QUARANTINED = "quarantined"
    REPLAYED = "replayed"
    DISCARDED = "discarded"


class AdapterManifest(Document):
    """The manifest document (08 §5.1)."""

    component: str
    display_name: str
    description: str | None = None
    direction: Direction
    contract_version: str
    schema_version: str
    triggers: list[str] = []
    capabilities: list[str] = []
    write_mode: WriteMode
    authority: Authority | None = None
    writable_fields: list[str] = []
    conflict_policy: ConflictPolicy | None = None
    idempotency: str | None = None
    health_check: str | None = None
    evidence_types: list[str] = []
    failure_behavior: FailureBehavior = FailureBehavior.RETRY_THEN_QUARANTINE
    #: ``None`` = on demand (manual/event-driven): never ``stale`` by time, only by outcome.
    expected_interval_seconds: int | None = None
    #: A disabled adapter rejects attempts and is hidden from Sync Health.
    enabled: bool = True


class SyncCoverage(Document):
    supported: int = 0
    generic: int = 0
    total: int = 0
    extra: dict[str, Any] = {}

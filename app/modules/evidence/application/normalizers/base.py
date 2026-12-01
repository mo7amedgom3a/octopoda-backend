"""The normalizer contract: deterministic, pure functions over a tool's raw JSON.

A normalizer never calls the network, never persists, never invents a target id and never stores
raw scanner payloads. It returns drafts; the application layer assigns ids and writes rows.
"""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from app.modules.evidence.domain.value_objects import EvidenceType, TargetType, Tool
from app.shared.vocabulary import Severity

#: Bumped whenever a mapping change alters normalized output; part of every evidence key.
NORMALIZER_VERSION = "checkov@1"


class MalformedToolOutputError(ValueError):
    """The tool did not return the JSON shape we can normalize."""


@dataclass(frozen=True, slots=True)
class RunContext:
    org_id: UUID
    architecture_id: UUID
    #: ``None`` for a source (repository) scan: evidence then targets the architecture only.
    version_id: UUID | None
    run_id: UUID
    observed_at: datetime
    source_version: str


@dataclass(frozen=True, slots=True)
class TargetRef:
    target_type: TargetType
    target_id: UUID


@dataclass(frozen=True, slots=True)
class EvidenceDraft:
    type: EvidenceType
    source: str
    source_version: str
    idempotency_key: str
    payload: dict[str, Any]
    targets: tuple[TargetRef, ...]


@dataclass(frozen=True, slots=True)
class FindingDraft:
    rule_id: str
    tool: Tool
    severity: Severity
    title: str
    message: str
    component_id: UUID | None
    connection_id: UUID | None
    file: str | None
    line: int | None
    frameworks: tuple[str, ...]
    fingerprint: str
    payload: dict[str, Any]
    evidence_key: str


@dataclass(frozen=True, slots=True)
class NormalizedResult:
    findings: tuple[FindingDraft, ...] = ()
    evidence: tuple[EvidenceDraft, ...] = ()
    warnings: tuple[str, ...] = ()
    stats: dict[str, int] = field(default_factory=dict)


def canonical_key(value: Any) -> str:
    """Stable SHA-256 over a JSON-serializable value (sorted keys, no whitespace)."""
    blob = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


__all__ = [
    "NORMALIZER_VERSION",
    "EvidenceDraft",
    "FindingDraft",
    "MalformedToolOutputError",
    "NormalizedResult",
    "RunContext",
    "TargetRef",
    "canonical_key",
    "digest",
]

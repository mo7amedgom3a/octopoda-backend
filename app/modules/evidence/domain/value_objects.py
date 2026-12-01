"""Evidence value objects."""

from enum import StrEnum
from typing import Any

from app.shared.entity import Document


class RunKind(StrEnum):
    SCAN = "scan"  # checkov/trivy/tflint/opa
    COST = "cost"  # infracost
    MODEL = "model"  # sandbox plan + scans + cost
    EMULATED = "emulated"  # localstack (post-MVP)


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    CANCELLED = "cancelled"


class StepStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"


class EvidenceType(StrEnum):
    FINDING = "finding"
    COST = "cost"
    PLAN_SUMMARY = "plan_summary"
    SCAN_SUMMARY = "scan_summary"
    PROOF = "proof"  # Phase 3


class Tool(StrEnum):
    CHECKOV = "checkov"
    TRIVY = "trivy"
    TFLINT = "tflint"
    OPA = "opa"
    INFRACOST = "infracost"
    OCTOPODA = "octopoda"


class FindingStatus(StrEnum):
    OPEN = "open"
    FIXED = "fixed"
    WAIVED = "waived"


class CostBasis(StrEnum):
    ESTIMATE = "estimate"
    MEASURED = "measured"


class TargetType(StrEnum):
    COMPONENT = "component"
    CONNECTION = "connection"
    ARCHITECTURE = "architecture"
    VERSION = "version"


class PlanSummary(Document):
    add: int = 0
    change: int = 0
    destroy: int = 0


class Artifact(Document):
    name: str
    uri: str
    key: str | None = None  # object key inside the remote bucket; local URIs carry the path
    sha256: str | None = None
    size_bytes: int | None = None


class FindingFix(Document):
    """One-click fix: change ops that become a proposal."""

    title: str
    ops: list[dict[str, Any]] = []


class CostAssumptions(Document):
    region: str
    requests_per_month: int | None = None
    rps: float | None = None
    notes: list[str] = []
    #: The in-house cost engine's snapshot metadata (hidden costs, what it could not price).
    profile: str | None = None
    price_book_version: str | None = None
    hidden_cents: int = 0
    unpriced: list[dict[str, Any]] = []
    hints: list[str] = []

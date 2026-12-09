"""Terraform module value objects."""

from enum import StrEnum

from app.shared.entity import Document


class ImportSource(StrEnum):
    UPLOAD = "upload"
    CI = "ci"


class IacFormat(StrEnum):
    TERRAFORM = "terraform"
    OPENTOFU = "opentofu"
    CLOUDFORMATION = "cloudformation"  # P2
    MERMAID = "mermaid"


class ExportTarget(StrEnum):
    TERRAFORM = "terraform"
    OPENTOFU = "opentofu"
    MERMAID = "mermaid"
    OCTO = "octo"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    QUARANTINED = "quarantined"
    CANCELLED = "cancelled"


class ManagedBy(StrEnum):
    """Per-file ownership (high-level §10.2)."""

    OCTOPODA = "octopoda"
    USER = "user"
    OBSERVED = "observed"


class SourceFile(Document):
    path: str
    sha256: str
    size_bytes: int | None = None


class Coverage(Document):
    supported: int = 0
    generic: int = 0
    total: int = 0


class UnmappedResource(Document):
    address: str
    type: str
    file: str | None = None
    line: int | None = None
    reason: str | None = None


class CheckStep(Document):
    """One sandbox check on a generated Terraform bundle (fmt, init, validate, tflint, test, plan)."""

    name: str
    ok: bool
    skipped: bool = False
    summary: str | None = None
    diagnostics: list[dict[str, object]] = []


class ValidationReport(Document):
    """What the sandbox said about a plan's rendered Terraform; ``passed`` when every run step is ok."""

    passed: bool = False
    bundle_hash: str | None = None
    steps: list[CheckStep] = []
    repairs: int = 0

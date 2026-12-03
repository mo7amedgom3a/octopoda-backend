"""Pydantic request/response schemas (API contract, exported to OpenAPI)."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.modules.terraform.domain.value_objects import Coverage, UnmappedResource


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class CoverageOut(ApiModel):
    supported: int
    generic: int
    total: int


class UnmappedOut(ApiModel):
    address: str
    type: str
    file: str | None = None
    line: int | None = None
    reason: str | None = None


class ImportErrorOut(ApiModel):
    code: str
    message: str


class ImportJobOut(ApiModel):
    id: str
    architecture_id: str
    project_id: str
    status: str
    coverage: CoverageOut
    unmapped: list[UnmappedOut]
    redaction_count: int
    change_set_id: str | None = None
    proposal_id: str | None = None
    error: dict[str, Any] | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ImportJobPageOut(ApiModel):
    data: list[ImportJobOut]
    next_cursor: str | None = None


class ImportLogEntryOut(ApiModel):
    at: datetime
    type: str
    payload: dict[str, Any]


class ImportLogPageOut(ApiModel):
    data: list[ImportLogEntryOut]
    next_cursor: str | None = None


class StartImportForm(ApiModel):
    """Multipart form fields (the file arrives as ``UploadFile``)."""

    architecture: str = Field(min_length=1, max_length=64, description="Architecture public id (arc_…)")


__all__ = [
    "CoverageOut",
    "ImportJobOut",
    "ImportJobPageOut",
    "ImportLogEntryOut",
    "ImportLogPageOut",
    "UnmappedOut",
]


def coverage_out(coverage: Coverage) -> CoverageOut:
    return CoverageOut(supported=coverage.supported, generic=coverage.generic, total=coverage.total)


def unmapped_out(entries: list[UnmappedResource]) -> list[UnmappedOut]:
    return [
        UnmappedOut(
            address=entry.address,
            type=entry.type,
            file=entry.file,
            line=entry.line,
            reason=entry.reason,
        )
        for entry in entries
    ]


class StartExportIn(ApiModel):
    target: Literal["terraform", "opentofu"] = "terraform"


class ExportJobOut(ApiModel):
    id: str
    architecture_id: str
    version_id: str
    target: str
    status: str
    bundle_hash: str | None = None
    diagnostics: list[dict[str, Any]]
    download_url: str | None = None
    created_at: datetime
    finished_at: datetime | None = None


class ExportJobPageOut(ApiModel):
    data: list[ExportJobOut]
    next_cursor: str | None = None


class HclFileOut(ApiModel):
    """One rendered module file. Paths may contain folders (`modules/network/main.tf`)."""

    path: str
    content: str
    language: str = "hcl"


class HclDiagnosticOut(ApiModel):
    level: str
    code: str
    message: str
    address: str | None = None
    file: str | None = None
    line: int | None = None


class HclModuleOut(ApiModel):
    """The deterministic module for one version, rendered live for the editor preview (no job)."""

    version_id: str
    seq: int
    target: str
    files: list[HclFileOut]
    diagnostics: list[HclDiagnosticOut]
    bundle_hash: str
    components: int

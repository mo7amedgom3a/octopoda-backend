"""Protocols git_integration needs (implemented in ``adapters/`` or ``infrastructure/``).

Git-local DTOs only: the adapters translate evidence/terraform/warehouse contracts into these, so
nothing here imports another module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID

from app.shared.vocabulary import ActorRef


@dataclass(frozen=True, slots=True)
class RepoSnapshot:
    full_name: str
    branch: str
    commit_sha: str
    root_path: str
    files: dict[str, str]
    skipped: tuple[str, ...] = ()  # paths not pulled (non-Terraform, too large)


class RepoSource(Protocol):
    """Where repository content comes from (mock fixtures now, the GitHub App later)."""

    provider: str

    def repositories(self) -> list[str]: ...

    async def exists(self, full_name: str) -> bool: ...

    async def fetch(self, full_name: str, *, branch: str, root_path: str) -> RepoSnapshot: ...


@dataclass(frozen=True, slots=True)
class ScanResult:
    run_id: UUID
    status: str
    summary: dict[str, int]
    plan: dict[str, Any] | None
    plan_error: dict[str, Any] | None
    plan_summary: dict[str, int] | None
    top_findings: tuple[dict[str, Any], ...] = ()
    error: dict[str, Any] | None = None


class RepoScanner(Protocol):
    async def scan(
        self,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        actor: ActorRef,
        files: dict[str, str],
        source_addresses: dict[str, str],
    ) -> ScanResult: ...


@dataclass(frozen=True, slots=True)
class ImportResult:
    import_id: UUID
    status: str
    coverage: dict[str, int]
    unmapped: tuple[str, ...]
    change_set_id: UUID | None
    proposal_id: UUID | None
    error: dict[str, Any] | None = None


class PlanImporter(Protocol):
    async def import_plan(
        self,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        actor: ActorRef,
        document: dict[str, Any],
        idempotency_key: str,
        commit_sha: str,
        branch: str,
        root_path: str,
    ) -> ImportResult: ...


@dataclass(frozen=True, slots=True)
class GraphNode:
    id: str
    handle: str
    kind: str
    overrides: dict[str, Any] = field(default_factory=dict)
    addresses: tuple[str, ...] = ()  # Terraform addresses from import ``sourceRefs``


class GraphReader(Protocol):
    async def head(self, org_id: UUID, architecture_id: UUID) -> list[GraphNode]: ...

    async def proposal(self, org_id: UUID, proposal_id: UUID) -> list[GraphNode] | None: ...


@dataclass(frozen=True, slots=True)
class CostDelta:
    current_cents: int
    proposed_cents: int
    delta_cents: int
    currency: str = "USD"


class CostReader(Protocol):
    async def cost_delta(self, org_id: UUID, proposal_id: UUID) -> CostDelta | None: ...


# --- version range (PR comment between two versions) ---------------------------------------------


@dataclass(frozen=True, slots=True)
class VersionInfo:
    id: UUID
    seq: int
    label: str


@dataclass(frozen=True, slots=True)
class VersionEdge:
    source: str  # handle
    target: str  # handle
    intent: str


@dataclass(frozen=True, slots=True)
class VersionContents:
    nodes: list[GraphNode]
    edges: list[VersionEdge]


class VersionReader(Protocol):
    async def resolve(self, org_id: UUID, architecture_id: UUID, ref: str) -> VersionInfo | None: ...

    async def contents(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> VersionContents: ...


@dataclass(frozen=True, slots=True)
class DeltaFinding:
    severity: str
    rule_id: str
    title: str
    file: str | None = None
    line: int | None = None
    component_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class FindingsDelta:
    base_scanned: bool
    head_scanned: bool
    new: tuple[DeltaFinding, ...]
    fixed: tuple[DeltaFinding, ...]
    new_by_severity: dict[str, int]
    fixed_by_severity: dict[str, int]
    unchanged: int
    waived: int
    truncated: bool = False


class FindingsDeltaReader(Protocol):
    async def delta(
        self, org_id: UUID, architecture_id: UUID, base_version_id: UUID, head_version_id: UUID
    ) -> FindingsDelta: ...


class EstimateReader(Protocol):
    async def total_cents(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> int | None: ...


__all__ = [
    "CostDelta",
    "CostReader",
    "DeltaFinding",
    "EstimateReader",
    "FindingsDelta",
    "FindingsDeltaReader",
    "GraphNode",
    "GraphReader",
    "ImportResult",
    "PlanImporter",
    "RepoScanner",
    "RepoSnapshot",
    "RepoSource",
    "ScanResult",
    "VersionContents",
    "VersionEdge",
    "VersionInfo",
    "VersionReader",
]

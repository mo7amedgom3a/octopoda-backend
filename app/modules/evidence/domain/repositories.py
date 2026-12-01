"""Repository ports for evidence.

Persistence is deliberately explicit: evidence rows are append-only, runs/steps and findings are
the mutable status surfaces, and cost snapshots are immutable. Each method takes ``org_id`` where a
query spans tenants; the service already resolved the tenant.
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.modules.evidence.domain.entities import (
    CostEstimate,
    CostLine,
    Evidence,
    EvidenceTarget,
    Finding,
    FindingWaiver,
    Run,
    RunStep,
    ScanPolicy,
    VersionWatch,
)
from app.modules.evidence.domain.value_objects import EvidenceType, FindingStatus, Tool
from app.shared.pagination import CursorKey
from app.shared.vocabulary import Severity


class RunRepository(Protocol):
    async def get(self, run_id: UUID) -> Run | None: ...

    async def insert(self, run: Run) -> Run: ...

    async def update(self, run: Run) -> None: ...

    async def latest(
        self, org_id: UUID, architecture_id: UUID, *, completed_only: bool = False
    ) -> Run | None: ...

    async def latest_for_version(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> Run | None:
        """The newest finished run of one version (any terminal status)."""
        ...

    async def exists_for_version(self, org_id: UUID, version_id: UUID) -> bool:
        """Any run (queued, running or finished) was ever started for this version."""
        ...

    async def has_active(self, org_id: UUID, architecture_id: UUID) -> bool:
        """A versioned scan of this architecture is queued or running."""
        ...


class RunStepRepository(Protocol):
    async def ensure(self, steps: Sequence[RunStep]) -> list[RunStep]:
        """Insert missing ``(run_id, name, attempt)`` steps; returns every step for the run."""

    async def list_for_run(self, run_id: UUID) -> list[RunStep]: ...

    async def update(self, step: RunStep) -> None: ...


class EvidenceRepository(Protocol):
    async def insert_if_absent(self, record: Evidence) -> tuple[Evidence, bool]:
        """Insert unless ``(org_id, idempotency_key)`` exists; returns the stored row."""

    async def get(self, evidence_id: UUID) -> Evidence | None: ...

    async def list_for_run(self, run_id: UUID) -> list[Evidence]: ...

    async def latest_for_version(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID, type: EvidenceType
    ) -> Evidence | None: ...

    async def supersede(self, old_id: UUID, new_id: UUID) -> None: ...


class EvidenceTargetRepository(Protocol):
    async def insert_many(self, targets: Sequence[EvidenceTarget]) -> None: ...


class FindingRepository(Protocol):
    async def get(self, finding_id: UUID) -> Finding | None: ...

    async def update(self, finding: Finding) -> None: ...

    async def refresh_waivers(self, org_id: UUID, at: datetime) -> None: ...

    async def upsert(self, finding: Finding) -> Finding: ...

    async def existing_evidence_id(self, org_id: UUID, version_id: UUID, fingerprint: str) -> UUID | None: ...

    async def find(
        self,
        org_id: UUID,
        architecture_id: UUID,
        version_id: UUID,
        *,
        severity: Severity | None,
        status: FindingStatus,
        after: CursorKey | None,
        limit: int,
    ) -> list[Finding]: ...

    async def summary(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID, *, status: FindingStatus
    ) -> dict[str, int]: ...

    async def mark_absent_fixed(
        self, org_id: UUID, version_id: UUID, fingerprints: set[str], *, tool: Tool
    ) -> int: ...

    async def live_for_version(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID, *, limit: int
    ) -> list[Finding]:
        """Open and waived findings of one version, worst first (the delta's input)."""
        ...

    async def for_run(self, org_id: UUID, run_id: UUID, *, limit: int) -> list[Finding]:
        """Findings of one run, worst first (source scans have no version to page by)."""
        ...

    async def mark_orphans(
        self,
        org_id: UUID,
        architecture_id: UUID,
        *,
        component_ids: frozenset[UUID],
        connection_ids: frozenset[UUID],
        at: datetime,
    ) -> tuple[int, int]:
        """Orphan findings (and their evidence) whose subject is not in the given live sets;
        clear the mark where the subject is back. Returns ``(orphaned, restored)``."""
        ...


class FindingWaiverRepository(Protocol):
    async def insert(self, waiver: FindingWaiver) -> FindingWaiver: ...

    async def active(self, org_id: UUID, fingerprint: str, *, at: datetime) -> FindingWaiver | None: ...

    async def active_for_fingerprints(
        self, org_id: UUID, fingerprints: Sequence[str], *, at: datetime
    ) -> dict[str, FindingWaiver]: ...

    async def revoke(self, waiver_id: UUID, *, at: datetime) -> None: ...


class CostEstimateRepository(Protocol):
    async def insert(self, estimate: CostEstimate, lines: Sequence[CostLine]) -> None: ...

    async def get_by_evidence(self, evidence_id: UUID) -> CostEstimate | None: ...

    async def latest(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID | None
    ) -> CostEstimate | None: ...

    async def lines_for(self, estimate_id: UUID) -> list[CostLine]: ...


class ScanPolicyRepository(Protocol):
    async def get(self, org_id: UUID, project_id: UUID) -> ScanPolicy | None: ...

    async def upsert(self, policy: ScanPolicy) -> ScanPolicy: ...

    async def auto_scan_projects(self, project_ids: Sequence[UUID]) -> set[UUID]:
        """The subset of ``project_ids`` that opted into auto-scan (cross-tenant, sweeper only)."""
        ...


class VersionWatchRepository(Protocol):
    async def try_lock(self) -> bool:
        """Transaction-scoped advisory lock: one sweeper per tick across API replicas."""
        ...

    async def get_many(self, architecture_ids: Sequence[UUID]) -> dict[UUID, VersionWatch]: ...

    async def upsert(self, watch: VersionWatch) -> None: ...

"""What the insights module needs from others. Adapters implement these over inbound ports.

Every call takes the ``org_id`` the API already resolved and an explicit id list, so the readers
never widen what the caller can see.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from app.shared.vocabulary import ActorRef


@dataclass(frozen=True, slots=True)
class ArchitectureEntry:
    id: UUID
    project_id: UUID
    project_name: str
    name: str
    provider: str
    region: str
    environment: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class VersionEntry:
    id: UUID
    architecture_id: UUID
    seq: int
    label: str
    message: str
    created_at: datetime
    created_by: ActorRef


@dataclass(frozen=True, slots=True)
class EstimateEntry:
    architecture_id: UUID
    version_id: UUID | None
    total_cents: int
    currency: str
    price_date: date
    created_at: datetime
    by_category: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ScanEntry:
    architecture_id: UUID
    run_id: UUID
    version_id: UUID | None
    status: str
    finished_at: datetime | None
    open_by_severity: dict[str, int] = field(default_factory=dict)
    waived: int = 0


@dataclass(frozen=True, slots=True)
class RuleEntry:
    rule_id: str
    tool: str
    severity: str
    title: str
    count: int
    architectures: int


@dataclass(frozen=True, slots=True)
class WaiverEntry:
    reason: str
    expires_at: datetime
    finding_id: UUID | None
    architecture_id: UUID | None
    rule_id: str | None
    title: str | None
    severity: str | None


@dataclass(frozen=True, slots=True)
class ActivityEntry:
    id: UUID
    occurred_at: datetime
    action: str
    outcome: str | None
    actor: ActorRef
    subject_type: str
    subject_id: str
    project_id: UUID | None
    architecture_id: UUID | None


class ArchitectureDirectory(Protocol):
    async def architectures(
        self, org_id: UUID, *, project_ids: Sequence[UUID] | None
    ) -> list[ArchitectureEntry]: ...

    async def project_count(self, org_id: UUID, *, project_ids: Sequence[UUID] | None) -> int: ...


class VersionReader(Protocol):
    async def latest(self, org_id: UUID, architecture_ids: Sequence[UUID]) -> dict[UUID, VersionEntry]: ...

    async def count_since(self, org_id: UUID, architecture_ids: Sequence[UUID], since: datetime) -> int: ...

    async def recent(self, org_id: UUID, architecture_id: UUID, *, limit: int) -> list[VersionEntry]: ...


class EvidenceReader(Protocol):
    async def latest_estimates(
        self, org_id: UUID, architecture_ids: Sequence[UUID]
    ) -> dict[UUID, EstimateEntry]: ...

    async def latest_scans(self, org_id: UUID, architecture_ids: Sequence[UUID]) -> dict[UUID, ScanEntry]: ...

    async def running_scans(self, org_id: UUID, architecture_ids: Sequence[UUID]) -> dict[UUID, UUID]: ...

    async def top_rules(
        self, org_id: UUID, version_ids: Sequence[UUID], *, limit: int
    ) -> list[RuleEntry]: ...

    async def expiring_waivers(
        self, org_id: UUID, *, until: datetime, architecture_ids: Sequence[UUID]
    ) -> list[WaiverEntry]: ...

    async def version_totals(
        self, org_id: UUID, architecture_id: UUID, version_ids: Sequence[UUID]
    ) -> dict[UUID, int]: ...


class ProposalReader(Protocol):
    async def open_counts(self, org_id: UUID, architecture_ids: Sequence[UUID]) -> dict[UUID, int]: ...


class SyncReader(Protocol):
    async def project_status(self, org_id: UUID, project_ids: Sequence[UUID]) -> dict[UUID, str]: ...


class PricingReader(Protocol):
    async def priced_regions(self, provider: str) -> frozenset[str] | None:
        """Regions with prices; ``None`` when the provider is not priced at all."""
        ...


class ActivityReader(Protocol):
    async def recent(
        self, org_id: UUID, *, limit: int, project_ids: Sequence[UUID] | None
    ) -> list[ActivityEntry]: ...

"""Read models the insights API renders (internal UUIDs; the API layer encodes public ids)."""

from dataclasses import dataclass, field
from datetime import date, datetime
from uuid import UUID

from app.modules.insights.domain.value_objects import CostStatus
from app.modules.insights.ports.outbound import (
    ActivityEntry,
    ArchitectureEntry,
    RuleEntry,
    VersionEntry,
)


@dataclass(frozen=True, slots=True)
class ArchitectureSummary:
    architecture: ArchitectureEntry
    latest_version: VersionEntry | None
    monthly_cents: int | None
    currency: str
    price_date: date | None
    cost_status: CostStatus
    by_category: dict[str, int]
    findings: dict[str, int]
    waived: int
    last_scan_at: datetime | None
    last_run_status: str | None
    scanned_version_id: UUID | None
    open_proposals: int
    sync_status: str | None
    #: The scan running right now, if any (the org pages show "Scanning…").
    scanning_run_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class Breakdown:
    key: str
    label: str
    monthly_cents: int
    architectures: int


@dataclass(frozen=True, slots=True)
class Overview:
    projects: int
    architectures: int
    versions_last_7_days: int
    open_proposals: int
    total_monthly_cents: int
    currency: str
    priced_architectures: int
    findings: dict[str, int]
    sync_by_status: dict[str, int]
    top_cost: tuple[ArchitectureSummary, ...]
    activity_visible: bool
    recent_activity: tuple[ActivityEntry, ...] = ()


@dataclass(frozen=True, slots=True)
class CostSummary:
    total_monthly_cents: int
    currency: str
    by_environment: tuple[Breakdown, ...]
    by_region: tuple[Breakdown, ...]
    by_project: tuple[Breakdown, ...]
    by_category: tuple[Breakdown, ...]
    by_architecture: tuple[ArchitectureSummary, ...]
    unpriced: tuple[ArchitectureSummary, ...]


@dataclass(frozen=True, slots=True)
class ExpiringWaiver:
    architecture: ArchitectureEntry
    finding_id: UUID | None
    rule_id: str | None
    title: str | None
    severity: str | None
    reason: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class SecuritySummary:
    findings: dict[str, int]
    waived: int
    scanned_architectures: int
    unscanned_architectures: int
    by_architecture: tuple[ArchitectureSummary, ...]
    top_rules: tuple[RuleEntry, ...]
    expiring_waivers: tuple[ExpiringWaiver, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class CostPoint:
    version: VersionEntry
    total_cents: int | None


@dataclass(frozen=True, slots=True)
class CostHistory:
    currency: str
    points: tuple[CostPoint, ...]

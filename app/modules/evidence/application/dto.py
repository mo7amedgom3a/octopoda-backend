"""Data transfer objects returned by use cases (no ORM leakage)."""

from dataclasses import dataclass, field

from app.modules.evidence.domain.entities import (
    CostEstimate,
    CostLine,
    Finding,
    FindingWaiver,
    Run,
    RunStep,
)


@dataclass(frozen=True, slots=True)
class RunView:
    run: Run
    steps: tuple[RunStep, ...]
    findings: dict[str, int]
    estimate_total_cents: int | None


@dataclass(frozen=True, slots=True)
class FindingPage:
    data: tuple[Finding, ...]
    next_cursor: str | None
    summary: dict[str, int]
    waivers: dict[str, FindingWaiver] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EstimateView:
    estimate: CostEstimate
    lines: tuple[CostLine, ...]

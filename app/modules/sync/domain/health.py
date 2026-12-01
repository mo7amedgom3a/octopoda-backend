"""Sync Health rules (08 §5.4) as a pure function of durable state and server time.

```
idle      never succeeded and not failing (registered, not run yet / only skipped)
error     the last finished attempt failed
stale     interval set and no success within 3 x interval
degraded  last success had warnings, or interval set and lag > 2 x interval
healthy   otherwise
```

Health is computed on read, so freshness is immediate (≤ 60 s SLO trivially met); the stored
``adapter_states.status`` records the outcome of the last finished attempt (healthy / degraded /
error) and is what changes trigger ``sync.status``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from app.modules.sync.domain.entities import AdapterState
from app.modules.sync.domain.value_objects import HealthStatus

STALE_FACTOR = 3
DEGRADED_FACTOR = 2


class Health(StrEnum):
    """What Sync Health reports (the stored ``HealthStatus`` plus ``idle``)."""

    HEALTHY = "healthy"
    DEGRADED = "degraded"
    STALE = "stale"
    ERROR = "error"
    IDLE = "idle"


#: Worst first: the project status is the worst adapter status (``idle`` only if all idle).
SEVERITY: dict[Health, int] = {
    Health.ERROR: 4,
    Health.STALE: 3,
    Health.DEGRADED: 2,
    Health.HEALTHY: 1,
    Health.IDLE: 0,
}


@dataclass(frozen=True, slots=True)
class HealthResult:
    status: Health
    reasons: tuple[str, ...]
    lag_seconds: int | None


def compute(state: AdapterState | None, interval_s: int | None, now: datetime) -> HealthResult:
    if state is None:
        return HealthResult(Health.IDLE, ("never run",), None)
    lag = int((now - state.last_success_at).total_seconds()) if state.last_success_at else None
    if state.status == HealthStatus.ERROR:
        message = (state.error or {}).get("message") or (state.error or {}).get("code") or "unknown error"
        return HealthResult(Health.ERROR, (f"last attempt failed: {message}",), lag)
    if lag is None:
        return HealthResult(Health.IDLE, ("no successful attempt yet",), None)
    if interval_s and lag > STALE_FACTOR * interval_s:
        return HealthResult(Health.STALE, (f"no success in {lag}s (expected every {interval_s}s)",), lag)
    reasons: list[str] = []
    warnings = (state.error or {}).get("warnings") if state.status == HealthStatus.DEGRADED else None
    if warnings:
        reasons += [f"warning: {warning}" for warning in warnings]
    elif state.status == HealthStatus.DEGRADED:
        reasons.append("last success had warnings")
    if interval_s and lag > DEGRADED_FACTOR * interval_s:
        reasons.append(f"lagging: {lag}s since last success (expected every {interval_s}s)")
    if reasons:
        return HealthResult(Health.DEGRADED, tuple(reasons), lag)
    return HealthResult(Health.HEALTHY, (), lag)


def worst(statuses: list[Health]) -> Health:
    active = [status for status in statuses if status != Health.IDLE]
    if not active:
        return Health.IDLE
    return max(active, key=lambda status: SEVERITY[status])


__all__ = ["DEGRADED_FACTOR", "STALE_FACTOR", "Health", "HealthResult", "compute", "worst"]

"""Public contract of the sync module.

* ``SyncPort.reporter`` side is the shared-kernel ``SyncReporter`` (``app.shared.sync``): modules
  and agents call ``start``/``finish``/``record`` inside their own transaction.
* ``project_health`` is the read side (agents' context freshness, MCP ``get_sync_health``, UI).

Wired in ``app/api/deps.py``: ``get_sync_port`` / ``build_sync_port``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from app.shared.sync import SyncFinish, SyncReporter, SyncStart


@dataclass(frozen=True, slots=True)
class AttemptDTO:
    id: UUID
    component: str
    trigger: str
    status: str  # running | succeeded | failed | skipped
    started_at: datetime
    finished_at: datetime | None
    change_set_id: UUID | None = None
    evidence_ids: tuple[UUID, ...] = ()
    error: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class AdapterHealthDTO:
    component: str
    display_name: str
    direction: str
    status: str  # healthy | degraded | stale | error | idle
    reasons: tuple[str, ...]
    running: bool
    last_attempt_at: datetime | None
    last_success_at: datetime | None
    lag_seconds: int | None
    expected_interval_seconds: int | None
    coverage: dict[str, Any] | None
    last_attempt: AttemptDTO | None = None


@dataclass(frozen=True, slots=True)
class ProjectHealthDTO:
    project_id: UUID
    status: str
    checked_at: datetime
    adapters: tuple[AdapterHealthDTO, ...] = field(default_factory=tuple)


class SyncPort(SyncReporter, Protocol):
    async def project_health(self, org_id: UUID, project_id: UUID) -> ProjectHealthDTO: ...


__all__ = [
    "AdapterHealthDTO",
    "AttemptDTO",
    "ProjectHealthDTO",
    "SyncFinish",
    "SyncPort",
    "SyncReporter",
    "SyncStart",
]

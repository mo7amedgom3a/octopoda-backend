"""Auto-scan on version creation (opt-in per project) and orphan marking.

Every applied change set freezes a version, so a canvas session produces a version per gesture.
Scanning each one would queue a sandbox per drag. The sweeper is **debounced** instead: on each
tick it reads every architecture's newest version that has been *quiet* for
``evidence_auto_scan_quiet_seconds`` (nothing newer since) and, once per new head:

1. **marks orphans**: findings (and their evidence) whose component/connection is not in that
   version get ``orphaned_at``; findings whose subject came back (a restore) are cleared. This runs
   for every architecture; it needs no opt-in and starts no sandbox;
2. **starts a scan** (trigger ``version.created``, system actor) when the project opted in, the
   version has no run yet and the architecture has no scan queued/running. When it is busy or the
   per-tick budget is spent, the head stays ``scan_pending`` and is retried on the next tick.

Superseded intermediate versions are never scanned: the version-range PR comment needs the two
ends, and they are the quiet heads. One sweeper works per tick across API replicas (a
transaction-scoped advisory lock); a crash before commit simply redoes the tick.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.modules.evidence.application.services import RunService
from app.modules.evidence.domain.entities import Run, VersionWatch
from app.modules.evidence.domain.repositories import (
    FindingRepository,
    RunRepository,
    ScanPolicyRepository,
    VersionWatchRepository,
)
from app.modules.evidence.ports.outbound import VersionHeadSource
from app.shared.clock import utcnow

log = get_logger(__name__)

HEADS_PER_TICK = 500


@dataclass(frozen=True, slots=True)
class AutoScanSettings:
    quiet_seconds: int = 60
    lookback_hours: int = 24
    max_starts: int = 3


@dataclass(slots=True)
class SweepResult:
    locked: bool = True
    processed: int = 0
    orphaned: int = 0
    restored: int = 0
    pending: int = 0
    started: list[Run] = field(default_factory=list)


class AutoScanSweeper:
    def __init__(
        self,
        *,
        heads: VersionHeadSource,
        policies: ScanPolicyRepository,
        watches: VersionWatchRepository,
        runs: RunRepository,
        findings: FindingRepository,
        starter: RunService,
        settings: AutoScanSettings,
    ) -> None:
        self._heads = heads
        self._policies = policies
        self._watches = watches
        self._runs = runs
        self._findings = findings
        self._starter = starter
        self._settings = settings

    async def sweep(self, now: datetime | None = None) -> SweepResult:
        """One tick inside the caller's transaction; the caller commits, then enqueues
        ``result.started``."""
        if not await self._watches.try_lock():
            return SweepResult(locked=False)
        now = now or utcnow()
        heads = await self._heads.quiet_heads(
            created_after=now - timedelta(hours=self._settings.lookback_hours),
            created_before=now - timedelta(seconds=self._settings.quiet_seconds),
            limit=HEADS_PER_TICK,
        )
        watches = await self._watches.get_many([head.architecture_id for head in heads])
        enabled = await self._policies.auto_scan_projects(
            sorted({head.project_id for head in heads}, key=str)
        )
        result = SweepResult()
        for head in heads:
            watch = watches.get(head.architecture_id)
            is_new = watch is None or watch.last_version_id != head.version_id
            if not is_new and not (watch is not None and watch.scan_pending):
                continue
            result.processed += 1
            if is_new:
                orphaned, restored = await self._findings.mark_orphans(
                    head.org_id,
                    head.architecture_id,
                    component_ids=head.component_ids,
                    connection_ids=head.connection_ids,
                    at=now,
                )
                result.orphaned += orphaned
                result.restored += restored
            pending, run = False, None
            if head.project_id in enabled and not await self._runs.exists_for_version(
                head.org_id, head.version_id
            ):
                if len(result.started) >= self._settings.max_starts or await self._runs.has_active(
                    head.org_id, head.architecture_id
                ):
                    pending = True
                    result.pending += 1
                else:
                    run = await self._starter.start_auto(
                        org_id=head.org_id,
                        project_id=head.project_id,
                        architecture_id=head.architecture_id,
                        version_id=head.version_id,
                    )
                    if run is not None:
                        result.started.append(run)
            await self._watches.upsert(
                VersionWatch(
                    architecture_id=head.architecture_id,
                    org_id=head.org_id,
                    project_id=head.project_id,
                    last_version_id=head.version_id,
                    scan_pending=pending,
                    run_id=run.id if run is not None else (watch.run_id if watch and not is_new else None),
                    processed_at=now,
                )
            )
        return result


SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


async def sweep_and_enqueue(
    sessions: SessionFactory,
    build: Callable[[AsyncSession], AutoScanSweeper],
    enqueue: Callable[[Run], Awaitable[None]],
) -> SweepResult:
    """One tick: sweep in its own transaction, commit, then start the scans it queued."""
    async with sessions() as session:
        result = await build(session).sweep()
        await session.commit()
    for run in result.started:
        try:
            await enqueue(run)
        except Exception as exc:  # noqa: BLE001 - a run that cannot start stays queued and visible
            log.warning("evidence.auto_scan.enqueue_failed", run_id=str(run.id), error=str(exc))
    if result.processed:
        log.info(
            "evidence.auto_scan.swept",
            processed=result.processed,
            started=len(result.started),
            pending=result.pending,
            orphaned=result.orphaned,
            restored=result.restored,
        )
    return result


async def run_loop(
    sessions: SessionFactory,
    build: Callable[[AsyncSession], AutoScanSweeper],
    enqueue: Callable[[Run], Awaitable[None]],
    *,
    interval: float,
) -> None:
    """The lifespan task: one sweep every ``interval`` seconds until cancelled."""
    while True:
        try:
            await sweep_and_enqueue(sessions, build, enqueue)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the loop must survive a database blip
            log.warning("evidence.auto_scan.failed", error=str(exc))
        await asyncio.sleep(interval)


__all__ = ["AutoScanSettings", "AutoScanSweeper", "SweepResult", "run_loop", "sweep_and_enqueue"]

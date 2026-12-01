"""Auto-scan sweeper decisions (in-memory fakes; SQL is covered by the evidence integration test)."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.modules.evidence.application.auto_scan import AutoScanSettings, AutoScanSweeper
from app.modules.evidence.domain.entities import Run, VersionWatch
from app.modules.evidence.ports.outbound import VersionHead
from app.shared.vocabulary import ActorRef, ActorType

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
ORG, OPTED, OTHER = uuid4(), uuid4(), uuid4()


def head(project: UUID = OPTED, architecture: UUID | None = None, version: UUID | None = None) -> VersionHead:
    return VersionHead(
        org_id=ORG,
        project_id=project,
        architecture_id=architecture or uuid4(),
        version_id=version or uuid4(),
        seq=1,
        created_at=NOW - timedelta(minutes=2),
        component_ids=frozenset({uuid4()}),
    )


class Heads:
    def __init__(self, heads: list[VersionHead]) -> None:
        self.heads = heads
        self.window: dict[str, Any] = {}

    async def quiet_heads(self, **window: Any) -> list[VersionHead]:
        self.window = window
        return self.heads


class Policies:
    async def auto_scan_projects(self, project_ids: Any) -> set[UUID]:
        return {OPTED} & set(project_ids)


class Watches:
    def __init__(self, locked: bool = True) -> None:
        self.locked = locked
        self.rows: dict[UUID, VersionWatch] = {}

    async def try_lock(self) -> bool:
        return self.locked

    async def get_many(self, ids: Any) -> dict[UUID, VersionWatch]:
        return {key: value for key, value in self.rows.items() if key in set(ids)}

    async def upsert(self, watch: VersionWatch) -> None:
        self.rows[watch.architecture_id] = watch


class Runs:
    def __init__(self) -> None:
        self.versions: set[UUID] = set()
        self.active: set[UUID] = set()

    async def exists_for_version(self, org_id: UUID, version_id: UUID) -> bool:
        return version_id in self.versions

    async def has_active(self, org_id: UUID, architecture_id: UUID) -> bool:
        return architecture_id in self.active


class Findings:
    def __init__(self) -> None:
        self.calls: list[UUID] = []

    async def mark_orphans(self, org_id: UUID, architecture_id: UUID, **_: Any) -> tuple[int, int]:
        self.calls.append(architecture_id)
        return 2, 1


class Starter:
    def __init__(self, runs: Runs) -> None:
        self.runs = runs

    async def start_auto(
        self, *, org_id: UUID, project_id: UUID, architecture_id: UUID, version_id: UUID
    ) -> Run:
        self.runs.versions.add(version_id)
        self.runs.active.add(architecture_id)
        return Run(
            org_id=org_id,
            architecture_id=architecture_id,
            version_id=version_id,
            kind="scan",
            trigger="version.created",
            requested_by=ActorRef(type=ActorType.SYSTEM, id="auto-scan"),
        )


def sweeper(
    heads: list[VersionHead], *, max_starts: int = 3, locked: bool = True
) -> tuple[AutoScanSweeper, Any]:
    runs = Runs()
    parts = {"heads": Heads(heads), "watches": Watches(locked), "runs": runs, "findings": Findings()}
    built = AutoScanSweeper(
        heads=parts["heads"],
        policies=Policies(),  # type: ignore[arg-type]
        watches=parts["watches"],
        runs=runs,  # type: ignore[arg-type]
        findings=parts["findings"],  # type: ignore[arg-type]
        starter=Starter(runs),  # type: ignore[arg-type]
        settings=AutoScanSettings(quiet_seconds=60, lookback_hours=24, max_starts=max_starts),
    )
    return built, parts


@pytest.mark.asyncio
async def test_opted_in_heads_scan_once_and_every_head_marks_orphans() -> None:
    opted, other = head(), head(project=OTHER)
    built, parts = sweeper([opted, other])
    result = await built.sweep(NOW)
    assert [run.version_id for run in result.started] == [opted.version_id]
    assert parts["findings"].calls == [opted.architecture_id, other.architecture_id]
    assert (result.orphaned, result.restored, result.processed) == (4, 2, 2)
    assert parts["heads"].window == {
        "created_after": NOW - timedelta(hours=24),
        "created_before": NOW - timedelta(seconds=60),
        "limit": 500,
    }
    again = await built.sweep(NOW)  # same heads: nothing new, nothing pending
    assert again.processed == 0 and again.started == []


@pytest.mark.asyncio
async def test_budget_and_busy_architectures_leave_heads_pending_until_free() -> None:
    first, second = head(), head()
    built, parts = sweeper([first, second], max_starts=1)
    result = await built.sweep(NOW)
    assert len(result.started) == 1 and result.pending == 1
    assert parts["watches"].rows[second.architecture_id].scan_pending is True

    retry = await built.sweep(NOW)  # pending head retried, orphans not re-marked
    assert [run.version_id for run in retry.started] == [second.version_id]
    assert parts["findings"].calls.count(second.architecture_id) == 1

    newer = head(architecture=first.architecture_id)  # first's scan is still active
    parts["heads"].heads = [newer]
    busy = await built.sweep(NOW)
    assert busy.started == [] and parts["watches"].rows[first.architecture_id].scan_pending
    parts["runs"].active.clear()
    assert [run.version_id for run in (await built.sweep(NOW)).started] == [newer.version_id]


@pytest.mark.asyncio
async def test_a_version_with_any_run_is_not_rescanned() -> None:
    existing = head()
    built, parts = sweeper([existing])
    parts["runs"].versions.add(existing.version_id)
    result = await built.sweep(NOW)
    assert result.started == [] and result.pending == 0 and result.processed == 1


@pytest.mark.asyncio
async def test_another_replica_holding_the_lock_skips_the_tick() -> None:
    built, parts = sweeper([head()], locked=False)
    result = await built.sweep(NOW)
    assert result.locked is False and result.processed == 0 and parts["findings"].calls == []

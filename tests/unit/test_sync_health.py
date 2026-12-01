"""Sync Health rules, manifests and the SyncService state machine (in-memory repository)."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.modules.sync.application import services as sync_services
from app.modules.sync.application.manifests import ManifestError, load_manifests, parse_manifest
from app.modules.sync.application.services import SYNC_STATUS_EVENT, SyncService, UnknownAdapterError
from app.modules.sync.domain.entities import AdapterRegistration, AdapterState, SyncAttempt
from app.modules.sync.domain.health import Health, compute, worst
from app.modules.sync.domain.value_objects import AttemptStatus, HealthStatus
from app.shared.pagination import CursorKey
from app.shared.sync import SyncComponent, SyncFinish, SyncOutcome, SyncStart

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
ORG, PROJECT = uuid4(), uuid4()


def state(**kw: Any) -> AdapterState:
    return AdapterState(org_id=ORG, project_id=PROJECT, component="github", **kw)


# --- health rules ----------------------------------------------------------------------------


def test_no_state_is_idle() -> None:
    assert compute(None, 60, NOW).status is Health.IDLE


def test_never_succeeded_is_idle() -> None:
    result = compute(state(last_attempt_at=NOW), 60, NOW)
    assert (result.status, result.lag_seconds) == (Health.IDLE, None)


def test_failure_is_error_with_the_reason() -> None:
    result = compute(state(status=HealthStatus.ERROR, error={"code": "x", "message": "boom"}), None, NOW)
    assert result.status is Health.ERROR
    assert result.reasons == ("last attempt failed: boom",)


@pytest.mark.parametrize(
    ("lag", "expected"),
    [
        (60, Health.HEALTHY),
        (120, Health.HEALTHY),  # exactly 2x is still fine
        (121, Health.DEGRADED),
        (180, Health.DEGRADED),  # exactly 3x is not yet stale
        (181, Health.STALE),
    ],
)
def test_interval_boundaries(lag: int, expected: Health) -> None:
    result = compute(state(last_success_at=NOW - timedelta(seconds=lag)), 60, NOW)
    assert (result.status, result.lag_seconds) == (expected, lag)


def test_on_demand_adapters_never_go_stale() -> None:
    result = compute(state(last_success_at=NOW - timedelta(days=400)), None, NOW)
    assert result.status is Health.HEALTHY


def test_success_with_warnings_is_degraded() -> None:
    result = compute(
        state(last_success_at=NOW, status=HealthStatus.DEGRADED, error={"warnings": ["trivy skipped"]}),
        None,
        NOW,
    )
    assert result.status is Health.DEGRADED
    assert result.reasons == ("warning: trivy skipped",)


def test_project_status_is_the_worst_non_idle_adapter() -> None:
    assert worst([Health.HEALTHY, Health.ERROR, Health.DEGRADED]) is Health.ERROR
    assert worst([Health.IDLE, Health.HEALTHY]) is Health.HEALTHY
    assert worst([Health.IDLE, Health.IDLE]) is Health.IDLE
    assert worst([]) is Health.IDLE


# --- manifests -------------------------------------------------------------------------------


def test_every_component_has_exactly_one_valid_manifest() -> None:
    manifests = load_manifests()
    assert set(manifests) == {component.value for component in SyncComponent}
    assert all(manifest.enabled for manifest in manifests.values())


BASE = """
component: x
displayName: X
direction: inbound
contractVersion: 1.0.0
schemaVersion: 1.0.0
writeMode: append
"""


def test_manifest_rejects_unknown_keys() -> None:
    with pytest.raises(ManifestError, match="extra"):
        parse_manifest(BASE + "colour: blue\n")


def test_outbound_adapter_must_render() -> None:
    with pytest.raises(ManifestError, match="not allowed"):
        parse_manifest(BASE.replace("direction: inbound", "direction: outbound"))


def test_propose_requires_writable_fields() -> None:
    with pytest.raises(ManifestError, match="writableFields"):
        parse_manifest(BASE.replace("writeMode: append", "writeMode: propose"))


def test_interval_must_be_positive() -> None:
    with pytest.raises(ManifestError, match="positive"):
        parse_manifest(BASE + "expectedIntervalSeconds: 0\n")


# --- service over an in-memory repository ------------------------------------------------------


class MemoryRepo:
    def __init__(self) -> None:
        self.states: dict[tuple[UUID, str], AdapterState] = {}
        self.attempts: dict[UUID, SyncAttempt] = {}
        self.events: list[dict[str, Any]] = []
        self.registrations: list[AdapterRegistration] = []

    async def upsert_registrations(self, registrations: list[AdapterRegistration]) -> None:
        self.registrations = registrations

    async def get_state(self, project_id: UUID, component: str) -> AdapterState | None:
        found = self.states.get((project_id, component))
        return found.model_copy(deep=True) if found else None

    async def list_states(self, org_id: UUID, project_id: UUID) -> list[AdapterState]:
        return [s for (p, _), s in self.states.items() if p == project_id and s.org_id == org_id]

    async def upsert_state(self, state: AdapterState) -> None:
        self.states[(state.project_id, state.component)] = state.model_copy(deep=True)

    async def insert_attempt(self, attempt: SyncAttempt) -> None:
        self.attempts[attempt.id] = attempt.model_copy(deep=True)

    async def update_attempt(self, attempt: SyncAttempt) -> None:
        self.attempts[attempt.id] = attempt.model_copy(deep=True)

    async def get_attempt(self, org_id: UUID, attempt_id: UUID) -> SyncAttempt | None:
        found = self.attempts.get(attempt_id)
        return found.model_copy(deep=True) if found and found.org_id == org_id else None

    async def attempt_by_key(self, org_id: UUID, component: str, key: str) -> SyncAttempt | None:
        return next(
            (
                a.model_copy(deep=True)
                for a in self.attempts.values()
                if a.org_id == org_id and a.component == component and a.idempotency_key == key
            ),
            None,
        )

    async def latest_attempts(self, org_id: UUID, project_id: UUID) -> dict[str, SyncAttempt]:
        latest: dict[str, SyncAttempt] = {}
        for attempt in sorted(self.attempts.values(), key=lambda a: (a.started_at, a.id)):
            if attempt.org_id == org_id and attempt.project_id == project_id:
                latest[attempt.component] = attempt
        return latest

    async def find_attempts(
        self, org_id: UUID, project_id: UUID, *, component: str | None, after: CursorKey | None, limit: int
    ) -> list[SyncAttempt]:
        rows = [
            a
            for a in self.attempts.values()
            if a.org_id == org_id
            and a.project_id == project_id
            and (component is None or a.component == component)
        ]
        rows.sort(key=lambda a: (a.started_at, a.id), reverse=True)
        if after is not None:
            rows = [a for a in rows if (a.started_at, a.id) < after]
        return rows[:limit]

    async def write_event(
        self,
        org_id: UUID,
        event_type: str,
        aggregate_id: UUID,
        architecture_id: UUID | None,
        payload: dict[str, Any],
    ) -> None:
        self.events.append({"type": event_type, "architecture": architecture_id, **payload})


@pytest.fixture
def repo() -> MemoryRepo:
    sync_services._registered = False
    return MemoryRepo()


def start(component: SyncComponent = SyncComponent.TERRAFORM_IMPORT, key: str | None = None) -> SyncStart:
    return SyncStart(
        org_id=ORG,
        project_id=PROJECT,
        component=component,
        trigger="manual.upload",
        architecture_id=uuid4(),
        idempotency_key=key,
    )


async def test_registry_is_upserted_on_first_attempt(repo: MemoryRepo) -> None:
    await SyncService(repo).start(start())
    assert {r.component for r in repo.registrations} == {c.value for c in SyncComponent}


async def test_success_with_coverage_and_warnings(repo: MemoryRepo) -> None:
    service = SyncService(repo)
    attempt_id = await service.start(start())
    health = await service.project_health(ORG, PROJECT)
    running = next(a for a in health.adapters if a.component == "terraform-import")
    assert (running.status, running.running) == ("idle", True)

    await service.finish(
        ORG,
        attempt_id,
        SyncFinish(
            outcome=SyncOutcome.SUCCEEDED,
            warnings=("aws_cloudwatch_dashboard imported as generic",),
            coverage={"supported": 23, "generic": 2, "total": 25},
        ),
    )
    adapter = next(
        a for a in (await service.project_health(ORG, PROJECT)).adapters if a.component == "terraform-import"
    )
    assert adapter.status == "degraded"
    assert adapter.coverage == {"supported": 23, "generic": 2, "total": 25}
    assert adapter.running is False
    assert repo.attempts[attempt_id].status is AttemptStatus.SUCCEEDED
    assert [e["status"] for e in repo.events if e["type"] == SYNC_STATUS_EVENT] == ["degraded"]


async def test_failure_marks_error_and_emits(repo: MemoryRepo) -> None:
    service = SyncService(repo)
    await service.record(start(SyncComponent.DSL), SyncFinish(outcome=SyncOutcome.SUCCEEDED))
    await service.record(
        start(SyncComponent.DSL),
        SyncFinish(outcome=SyncOutcome.FAILED, error={"code": "x", "message": "rejected"}),
    )
    health = await service.project_health(ORG, PROJECT)
    dsl = next(a for a in health.adapters if a.component == "dsl")
    assert dsl.status == "error"
    assert dsl.reasons == ("last attempt failed: rejected",)
    assert health.status == "error"
    assert [e["status"] for e in repo.events] == ["error"]  # healthy→healthy emits nothing


async def test_recovery_after_error(repo: MemoryRepo) -> None:
    service = SyncService(repo)
    await service.record(start(SyncComponent.DSL), SyncFinish(outcome=SyncOutcome.FAILED))
    await service.record(start(SyncComponent.DSL), SyncFinish(outcome=SyncOutcome.SUCCEEDED))
    dsl = next(a for a in (await service.project_health(ORG, PROJECT)).adapters if a.component == "dsl")
    assert dsl.status == "healthy"


async def test_skipped_keeps_the_previous_status(repo: MemoryRepo) -> None:
    service = SyncService(repo)
    await service.record(start(SyncComponent.COST), SyncFinish(outcome=SyncOutcome.SUCCEEDED))
    await service.record(start(SyncComponent.COST), SyncFinish(outcome=SyncOutcome.SKIPPED))
    cost = next(a for a in (await service.project_health(ORG, PROJECT)).adapters if a.component == "cost")
    assert (cost.status, cost.last_attempt.status if cost.last_attempt else None) == ("healthy", "skipped")


async def test_idempotent_start_and_finish_by_key(repo: MemoryRepo) -> None:
    service = SyncService(repo)
    first = await service.start(start(key="import-1"))
    second = await service.start(start(key="import-1"))
    assert first == second
    await service.finish_by_key(
        ORG, SyncComponent.TERRAFORM_IMPORT, "import-1", SyncFinish(outcome=SyncOutcome.SUCCEEDED)
    )
    await service.finish_by_key(
        ORG, SyncComponent.TERRAFORM_IMPORT, "import-1", SyncFinish(outcome=SyncOutcome.FAILED)
    )
    assert repo.attempts[first].status is AttemptStatus.SUCCEEDED  # finishing twice is a no-op
    await service.finish_by_key(
        ORG, SyncComponent.TERRAFORM_IMPORT, "missing", SyncFinish(outcome=SyncOutcome.FAILED)
    )


async def test_disabled_or_unknown_adapters_are_rejected(
    repo: MemoryRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = SyncService(repo)
    github = service._manifests["github"]
    monkeypatch.setitem(service._manifests, "github", github.model_copy(update={"enabled": False}))
    with pytest.raises(UnknownAdapterError):
        await service.start(start(SyncComponent.GITHUB))
    health = await service.project_health(ORG, PROJECT)
    assert "github" not in {a.component for a in health.adapters}


async def test_project_with_nothing_run_is_idle(repo: MemoryRepo) -> None:
    health = await SyncService(repo).project_health(ORG, PROJECT)
    assert health.status == "idle"
    assert all(a.status == "idle" for a in health.adapters)


async def test_tenant_isolation(repo: MemoryRepo) -> None:
    service = SyncService(repo)
    await service.record(start(SyncComponent.DSL), SyncFinish(outcome=SyncOutcome.FAILED))
    other = await service.project_health(uuid4(), PROJECT)
    assert other.status == "idle"

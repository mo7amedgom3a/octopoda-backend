"""Sync use cases: record adapter attempts (from every module) and report project Sync Health.

``SyncService`` implements :class:`app.shared.sync.SyncReporter` (and ``SyncPort``) structurally.
It is a read model and registry, not an orchestrator (D12): owning modules run their work and
report here, in their own transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from app.core.errors import OctopodaError
from app.core.ids import IdPrefix, decode, encode
from app.modules.sync.application.manifests import load_manifests
from app.modules.sync.application.policy import ERROR_INVALID, ERROR_UNKNOWN_ADAPTER, require_read
from app.modules.sync.domain.entities import AdapterRegistration, AdapterState, SyncAttempt
from app.modules.sync.domain.health import Health, compute, worst
from app.modules.sync.domain.repositories import SyncRepository
from app.modules.sync.domain.value_objects import (
    AdapterManifest,
    AttemptStatus,
    HealthStatus,
    SyncCoverage,
)
from app.modules.sync.ports.inbound import AdapterHealthDTO, AttemptDTO, ProjectHealthDTO
from app.shared.authz import ActorContext
from app.shared.clock import utcnow
from app.shared.ids import new_id
from app.shared.pagination import CursorKey, clamp_limit, decode_cursor, encode_cursor
from app.shared.sync import SyncComponent, SyncFinish, SyncOutcome, SyncStart

SYNC_STATUS_EVENT = "sync.status"

_ATTEMPT_STATUS: dict[SyncOutcome, AttemptStatus] = {
    SyncOutcome.SUCCEEDED: AttemptStatus.SUCCEEDED,
    SyncOutcome.FAILED: AttemptStatus.FAILED,
    SyncOutcome.SKIPPED: AttemptStatus.SKIPPED,
}

#: Process-wide: the registry rows are upserted once per process (they are idempotent anyway).
_registered = False


class UnknownAdapterError(OctopodaError):
    status_code = 422
    code = ERROR_UNKNOWN_ADAPTER


class InvalidSyncQueryError(OctopodaError):
    status_code = 422
    code = ERROR_INVALID


@dataclass(frozen=True, slots=True)
class AttemptPage:
    data: tuple[AttemptDTO, ...]
    next_cursor: str | None


class SyncService:
    def __init__(self, repository: SyncRepository) -> None:
        self._repo = repository
        self._manifests = load_manifests()
        self._architectures: dict[UUID, UUID] = {}  # attempt id → architecture (this instance)

    # -- reporter (SyncReporter) ------------------------------------------------------------------

    async def start(self, attempt: SyncStart) -> UUID:
        manifest = self._manifest(attempt.component.value)
        await self._ensure_registered()
        if attempt.idempotency_key:
            existing = await self._repo.attempt_by_key(
                attempt.org_id, manifest.component, attempt.idempotency_key
            )
            if existing is not None:
                return existing.id
        now = utcnow()
        row = SyncAttempt(
            org_id=attempt.org_id,
            project_id=attempt.project_id,
            component=manifest.component,
            trigger=attempt.trigger[:64],
            idempotency_key=attempt.idempotency_key,
            status=AttemptStatus.RUNNING,
            started_at=now,
        )
        await self._repo.insert_attempt(row)
        if attempt.architecture_id is not None:
            self._architectures[row.id] = attempt.architecture_id
        state = await self._state(attempt.org_id, attempt.project_id, manifest)
        state.last_attempt_at = now
        state.updated_at = now
        await self._repo.upsert_state(state)
        return row.id

    async def finish(self, org_id: UUID, attempt_id: UUID, result: SyncFinish) -> None:
        attempt = await self._repo.get_attempt(org_id, attempt_id)
        if attempt is None or attempt.status != AttemptStatus.RUNNING:
            return  # unknown or already finished: finishing is idempotent
        now = utcnow()
        attempt.status = _ATTEMPT_STATUS[result.outcome]
        attempt.finished_at = now
        attempt.error = dict(result.error) if result.error else None
        attempt.change_set_id = result.change_set_id
        attempt.evidence_ids = list(result.evidence_ids)
        await self._repo.update_attempt(attempt)

        manifest = self._manifest(attempt.component)
        state = await self._state(org_id, attempt.project_id, manifest)
        previous = state.status
        if result.outcome is SyncOutcome.SUCCEEDED:
            state.last_success_at = now
            state.status = HealthStatus.DEGRADED if result.warnings else HealthStatus.HEALTHY
            state.error = {"warnings": list(result.warnings)} if result.warnings else None
            if result.coverage is not None:
                state.coverage = SyncCoverage(
                    supported=int(result.coverage.get("supported", 0)),
                    generic=int(result.coverage.get("generic", 0)),
                    total=int(result.coverage.get("total", 0)),
                )
        elif result.outcome is SyncOutcome.FAILED:
            state.status = HealthStatus.ERROR
            state.error = dict(result.error) if result.error else {"code": "failed"}
        state.updated_at = now
        await self._repo.upsert_state(state)
        if state.status != previous or result.outcome is SyncOutcome.FAILED:
            await self._emit(org_id, attempt, state)

    async def finish_by_key(
        self, org_id: UUID, component: SyncComponent, idempotency_key: str, result: SyncFinish
    ) -> None:
        attempt = await self._repo.attempt_by_key(org_id, component.value, idempotency_key)
        if attempt is not None:
            await self.finish(org_id, attempt.id, result)

    async def record(self, attempt: SyncStart, result: SyncFinish) -> UUID:
        attempt_id = await self.start(attempt)
        await self.finish(attempt.org_id, attempt_id, result)
        return attempt_id

    # -- read side --------------------------------------------------------------------------------

    async def project_health(self, org_id: UUID, project_id: UUID) -> ProjectHealthDTO:
        now = utcnow()
        states = {state.component: state for state in await self._repo.list_states(org_id, project_id)}
        latest = await self._repo.latest_attempts(org_id, project_id)
        adapters: list[AdapterHealthDTO] = []
        for component in sorted(self._manifests):
            manifest = self._manifests[component]
            if not manifest.enabled:
                continue
            state = states.get(component)
            result = compute(state, manifest.expected_interval_seconds, now)
            last = latest.get(component)
            adapters.append(
                AdapterHealthDTO(
                    component=component,
                    display_name=manifest.display_name,
                    direction=manifest.direction.value,
                    status=result.status.value,
                    reasons=result.reasons,
                    running=last is not None and last.status == AttemptStatus.RUNNING,
                    last_attempt_at=state.last_attempt_at if state else None,
                    last_success_at=state.last_success_at if state else None,
                    lag_seconds=result.lag_seconds,
                    expected_interval_seconds=manifest.expected_interval_seconds,
                    coverage=_coverage(state),
                    last_attempt=_attempt_dto(last) if last else None,
                )
            )
        overall = worst([Health(adapter.status) for adapter in adapters])
        return ProjectHealthDTO(
            project_id=project_id, status=overall.value, checked_at=now, adapters=tuple(adapters)
        )

    async def health_for(self, actor: ActorContext, project_id: UUID) -> ProjectHealthDTO:
        require_read(actor)
        return await self.project_health(actor.org_id, project_id)

    async def attempts(
        self,
        actor: ActorContext,
        project_id: UUID,
        *,
        component: str | None,
        cursor: str | None,
        limit: int | None,
    ) -> AttemptPage:
        require_read(actor)
        if component is not None and component not in self._manifests:
            raise InvalidSyncQueryError(f"Unknown adapter {component!r}")
        size = clamp_limit(limit)
        rows = await self._repo.find_attempts(
            actor.org_id, project_id, component=component, after=_after(cursor), limit=size + 1
        )
        page, more = rows[:size], len(rows) > size
        next_cursor = (
            encode_cursor(page[-1].started_at, encode(IdPrefix.SYNC_ATTEMPT, page[-1].id))
            if more and page
            else None
        )
        return AttemptPage(data=tuple(_attempt_dto(row) for row in page), next_cursor=next_cursor)

    def manifests(self) -> list[AdapterManifest]:
        return [self._manifests[key] for key in sorted(self._manifests)]

    # -- helpers ----------------------------------------------------------------------------------

    def _manifest(self, component: str) -> AdapterManifest:
        manifest = self._manifests.get(component)
        if manifest is None or not manifest.enabled:
            raise UnknownAdapterError(
                f"Adapter {component!r} is not registered or not enabled",
                details={"component": component},
            )
        return manifest

    async def _ensure_registered(self) -> None:
        global _registered
        if _registered:
            return
        await self._repo.upsert_registrations(
            [
                AdapterRegistration(
                    id=new_id(),
                    component=manifest.component,
                    contract_version=manifest.contract_version,
                    schema_version=manifest.schema_version,
                    manifest=manifest,
                    enabled=manifest.enabled,
                )
                for manifest in self._manifests.values()
            ]
        )
        _registered = True

    async def _state(self, org_id: UUID, project_id: UUID, manifest: AdapterManifest) -> AdapterState:
        state = await self._repo.get_state(project_id, manifest.component)
        if state is not None:
            return state
        return AdapterState(
            org_id=org_id,
            project_id=project_id,
            component=manifest.component,
            status=HealthStatus.HEALTHY,
            expected_interval_s=manifest.expected_interval_seconds,
        )

    async def _emit(self, org_id: UUID, attempt: SyncAttempt, state: AdapterState) -> None:
        manifest = self._manifests[attempt.component]
        health = compute(state, manifest.expected_interval_seconds, utcnow())
        await self._repo.write_event(
            org_id,
            SYNC_STATUS_EVENT,
            attempt.project_id,
            self._architectures.get(attempt.id),
            {
                "projectId": encode(IdPrefix.PROJECT, attempt.project_id),
                "component": attempt.component,
                "status": health.status.value,
                "reasons": list(health.reasons),
                "attemptId": encode(IdPrefix.SYNC_ATTEMPT, attempt.id),
            },
        )


def _coverage(state: AdapterState | None) -> dict[str, int] | None:
    if state is None or state.coverage is None:
        return None
    coverage = state.coverage
    total = coverage.total or (coverage.supported + coverage.generic)
    return {"supported": coverage.supported, "generic": coverage.generic, "total": total}


def _attempt_dto(attempt: SyncAttempt) -> AttemptDTO:
    return AttemptDTO(
        id=attempt.id,
        component=attempt.component,
        trigger=attempt.trigger,
        status=attempt.status.value,
        started_at=attempt.started_at,
        finished_at=attempt.finished_at,
        change_set_id=attempt.change_set_id,
        evidence_ids=tuple(attempt.evidence_ids),
        error=attempt.error,
    )


def _after(cursor: str | None) -> CursorKey | None:
    if not cursor:
        return None
    try:
        moment, public = decode_cursor(cursor)
        return moment, decode(public, IdPrefix.SYNC_ATTEMPT)
    except ValueError as exc:
        raise InvalidSyncQueryError("Malformed cursor") from exc


__all__ = [
    "SYNC_STATUS_EVENT",
    "AttemptPage",
    "InvalidSyncQueryError",
    "SyncService",
    "UnknownAdapterError",
]

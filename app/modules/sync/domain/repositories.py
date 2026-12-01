"""Repository port for sync: registry rows, per-project adapter state and attempts."""

from typing import Any, Protocol
from uuid import UUID

from app.modules.sync.domain.entities import AdapterRegistration, AdapterState, SyncAttempt
from app.shared.pagination import CursorKey


class SyncRepository(Protocol):
    async def upsert_registrations(self, registrations: list[AdapterRegistration]) -> None: ...

    async def get_state(self, project_id: UUID, component: str) -> AdapterState | None: ...

    async def list_states(self, org_id: UUID, project_id: UUID) -> list[AdapterState]: ...

    async def upsert_state(self, state: AdapterState) -> None: ...

    async def insert_attempt(self, attempt: SyncAttempt) -> None: ...

    async def update_attempt(self, attempt: SyncAttempt) -> None: ...

    async def get_attempt(self, org_id: UUID, attempt_id: UUID) -> SyncAttempt | None: ...

    async def attempt_by_key(self, org_id: UUID, component: str, key: str) -> SyncAttempt | None: ...

    async def latest_attempts(self, org_id: UUID, project_id: UUID) -> dict[str, SyncAttempt]: ...

    async def find_attempts(
        self,
        org_id: UUID,
        project_id: UUID,
        *,
        component: str | None,
        after: CursorKey | None,
        limit: int,
    ) -> list[SyncAttempt]: ...

    async def write_event(
        self,
        org_id: UUID,
        event_type: str,
        aggregate_id: UUID,
        architecture_id: UUID | None,
        payload: dict[str, Any],
    ) -> None: ...


__all__ = ["SyncRepository"]

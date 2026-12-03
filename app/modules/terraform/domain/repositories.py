"""Repository ports (Protocols) implemented in ``infrastructure``.

The application layer depends on these, never on the SQL implementation: that is what keeps the
import/export pipeline testable with an in-memory repository and the layering honest.
"""

from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.modules.terraform.domain.entities import ExportJob, ImportJob
from app.shared.pagination import CursorKey


class ImportJobRepository(Protocol):
    async def insert(self, job: ImportJob) -> ImportJob | None: ...

    async def get(self, job_id: UUID) -> ImportJob | None: ...

    async def get_by_key(self, org_id: UUID, idempotency_key: str) -> ImportJob | None: ...

    async def update(self, job: ImportJob) -> ImportJob: ...

    async def write_progress(self, job: ImportJob, *, step: str, percent: int) -> None: ...

    async def write_event(self, job: ImportJob, event_type: str, payload: dict[str, object]) -> None: ...

    async def progress(
        self, org_id: UUID, job_id: UUID, *, after: CursorKey | None, limit: int
    ) -> list[tuple[datetime, UUID, str, dict[str, object]]]: ...

    async def find(
        self, org_id: UUID, architecture_id: UUID, *, after: CursorKey | None, limit: int
    ) -> list[ImportJob]:
        """Newest first; ``after`` is the ordering key of the last row of the previous page."""
        ...


class ExportJobRepository(Protocol):
    async def insert(self, job: ExportJob) -> ExportJob: ...

    async def get(self, job_id: UUID) -> ExportJob | None: ...

    async def update(self, job: ExportJob) -> ExportJob: ...

    async def write_event(self, job: ExportJob, event_type: str, payload: dict[str, object]) -> None: ...

    async def find_for_version(self, org_id: UUID, version_id: UUID, target: str) -> ExportJob | None: ...

    async def find(
        self, org_id: UUID, architecture_id: UUID, *, after: CursorKey | None, limit: int
    ) -> list[ExportJob]:
        """Newest first; ``after`` is the ordering key of the last row of the previous page."""
        ...


__all__ = ["ExportJobRepository", "ImportJobRepository"]

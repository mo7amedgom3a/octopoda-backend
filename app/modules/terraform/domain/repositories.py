"""Repository ports (Protocols) implemented in ``infrastructure``.

The application layer depends on these, never on the SQL implementation: that is what keeps the
import/export pipeline testable with an in-memory repository and the layering honest.
"""

from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.modules.terraform.domain.entities import ExportJob, ImportJob, TerraformPlan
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


class TerraformPlanRepository(Protocol):
    async def insert(self, plan: TerraformPlan) -> TerraformPlan: ...

    async def get(self, org_id: UUID, plan_id: UUID) -> TerraformPlan | None: ...

    async def update(self, plan: TerraformPlan) -> TerraformPlan: ...

    async def latest(self, org_id: UUID, architecture_id: UUID) -> TerraformPlan | None:
        """The newest plan that is not superseded (a draft, else the approved one)."""
        ...

    async def approved(self, org_id: UUID, architecture_id: UUID) -> TerraformPlan | None:
        """The approved plan in force, if any (at most one per architecture)."""
        ...

    async def supersede_others(
        self, org_id: UUID, architecture_id: UUID, keep: UUID, *, drafts_only: bool = False
    ) -> int:
        """Mark the architecture's other open plans superseded (only drafts with ``drafts_only``)."""
        ...

    async def find(self, org_id: UUID, architecture_id: UUID, *, limit: int) -> list[TerraformPlan]:
        """Newest first."""
        ...


__all__ = ["ExportJobRepository", "ImportJobRepository", "TerraformPlanRepository"]

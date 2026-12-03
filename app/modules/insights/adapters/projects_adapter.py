"""``ArchitectureDirectory`` over the projects module's ``ProjectsDirectory``."""

from collections.abc import Sequence
from uuid import UUID

from app.modules.insights.ports.outbound import ArchitectureEntry
from app.modules.projects.ports.inbound import ProjectsDirectory


class ProjectsDirectoryAdapter:
    def __init__(self, directory: ProjectsDirectory) -> None:
        self._directory = directory

    async def architectures(
        self, org_id: UUID, *, project_ids: Sequence[UUID] | None
    ) -> list[ArchitectureEntry]:
        rows = await self._directory.org_architectures(org_id, project_ids=project_ids)
        return [
            ArchitectureEntry(
                id=row.architecture_id,
                project_id=row.project_id,
                project_name=row.project_name,
                name=row.name,
                provider=str(row.provider),
                region=row.region,
                environment=str(row.environment),
                created_at=row.created_at,
            )
            for row in rows
        ]

    async def project_count(self, org_id: UUID, *, project_ids: Sequence[UUID] | None) -> int:
        return await self._directory.project_count(org_id, project_ids=project_ids)


__all__ = ["ProjectsDirectoryAdapter"]

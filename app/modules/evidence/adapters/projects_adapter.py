"""``ArchitectureReader`` over the projects module's inbound port.

Evidence needs the architecture's provider/region to price a version. It never loads the
architecture row itself, so the projects module stays the only owner of that data.
"""

from uuid import UUID

from app.modules.evidence.ports.outbound import ArchitectureScope
from app.modules.projects.ports.inbound import ProjectsFacade


class ProjectsArchitectureReader:
    def __init__(self, projects: ProjectsFacade) -> None:
        self._projects = projects

    async def scope(self, org_id: UUID, architecture_id: UUID) -> ArchitectureScope | None:
        found = await self._projects.get_architecture_scope(org_id, architecture_id)
        if found is None:
            return None
        return ArchitectureScope(
            project_id=found.project_id,
            provider=found.provider,
            region=found.region,
        )


__all__ = ["ProjectsArchitectureReader"]

"""`ProjectsScope` over the projects facade.

Only ``propose()`` needs it (WH15): the HTTP path already carries the project id from
``ArchitectureContext``, but a caller that arrives through ``WarehousePort`` has an architecture
id and nothing else.
"""

from uuid import UUID

from app.modules.projects.ports.inbound import ProjectsFacade


class ProjectsScopeAdapter:
    def __init__(self, facade: ProjectsFacade) -> None:
        self._facade = facade

    async def project_for(self, org_id: UUID, architecture_id: UUID) -> UUID | None:
        scope = await self._facade.get_architecture_scope(org_id, architecture_id)
        return scope.project_id if scope is not None else None

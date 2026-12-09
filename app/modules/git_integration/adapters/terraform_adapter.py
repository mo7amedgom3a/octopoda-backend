"""Plan import through the terraform module's ``PlanImportPort``."""

from typing import Any
from uuid import UUID

from app.modules.git_integration.ports.outbound import ImportResult, RenderedExport
from app.modules.terraform.ports.inbound import (
    DraftRenderPort,
    GitExportPort,
    PlanImportPort,
    PlanImportRequest,
)
from app.shared.vocabulary import ActorRef


class TerraformPlanImporter:
    def __init__(self, importer: PlanImportPort) -> None:
        self._importer = importer

    async def import_plan(
        self,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        actor: ActorRef,
        document: dict[str, Any],
        idempotency_key: str,
        commit_sha: str,
        branch: str,
        root_path: str,
        reconcile: bool = False,
        baseline: dict[str, Any] | None = None,
    ) -> ImportResult:
        result = await self._importer.import_plan(
            PlanImportRequest(
                org_id=org_id,
                project_id=project_id,
                architecture_id=architecture_id,
                requested_by=actor,
                document=document,
                idempotency_key=idempotency_key,
                commit_sha=commit_sha,
                branch=branch,
                root_path=root_path,
                reconcile=reconcile,
                baseline=baseline,
            )
        )
        return ImportResult(
            import_id=result.import_id,
            status=result.status,
            coverage=dict(result.coverage),
            unmapped=result.unmapped,
            change_set_id=result.change_set_id,
            proposal_id=result.proposal_id,
            error=result.error,
            in_sync=result.in_sync,
            reconcile=result.reconcile,
        )


__all__ = ["TerraformManagedExporter", "TerraformPlanImporter", "TerraformProposalRenderer"]


class TerraformManagedExporter:
    """``ManagedExporter`` over terraform's ``GitExportPort``."""

    def __init__(self, port: GitExportPort) -> None:
        self._port = port

    async def render_version(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID, *, managed_root: str
    ) -> RenderedExport | None:
        module = await self._port.render_version(
            org_id, architecture_id, version_id, managed_root=managed_root
        )
        if module is None:
            return None
        return RenderedExport(
            version_id=module.version_id,
            seq=module.seq,
            files=dict(module.files),
            addresses=dict(module.addresses),
        )

    async def baseline(
        self, plan_document: dict[str, Any] | None, addresses: dict[str, UUID], files: dict[str, str]
    ) -> dict[str, Any]:
        return await self._port.baseline(plan_document, addresses, files)


class TerraformProposalRenderer:
    """The module tree a proposal would produce, through terraform's ``DraftRenderPort``."""

    def __init__(self, render: DraftRenderPort) -> None:
        self._render = render

    async def render(
        self, *, org_id: UUID, architecture_id: UUID, proposal_id: UUID
    ) -> dict[str, str] | None:
        module = await self._render.render_draft(org_id, architecture_id, proposal_id)
        return dict(module.files) if module is not None else None

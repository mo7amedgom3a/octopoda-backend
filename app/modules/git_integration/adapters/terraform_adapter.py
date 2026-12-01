"""Plan import through the terraform module's ``PlanImportPort``."""

from typing import Any
from uuid import UUID

from app.modules.git_integration.ports.outbound import ImportResult
from app.modules.terraform.ports.inbound import PlanImportPort, PlanImportRequest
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
        )


__all__ = ["TerraformPlanImporter"]

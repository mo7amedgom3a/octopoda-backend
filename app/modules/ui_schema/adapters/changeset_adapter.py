"""`ChangeSubmitter` over the warehouse's ``ChangeSetPort`` (the canvas write path)."""

from typing import Any
from uuid import UUID

from app.modules.ui_schema.ports.outbound import ProvenanceEntry, SubmitOutcome
from app.modules.warehouse.ports.inbound import ChangeSetOutcomeDTO, ChangeSetPort
from app.shared.authz import ActorContext


class WarehouseChangeSubmitter:
    def __init__(self, port: ChangeSetPort) -> None:
        self._port = port

    async def submit(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        archived: bool,
        base_revision: int,
        ops: list[dict[str, Any]],
        idempotency_key: str,
        source_ref: str,
    ) -> SubmitOutcome:
        return _outcome(
            await self._port.submit(
                actor,
                org_id=org_id,
                project_id=project_id,
                architecture_id=architecture_id,
                archived=archived,
                base_revision=base_revision,
                ops=ops,
                source_ref=source_ref,
                idempotency_key=idempotency_key,
            )
        )

    async def dry_run(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        archived: bool,
        base_revision: int,
        ops: list[dict[str, Any]],
    ) -> SubmitOutcome:
        return _outcome(
            await self._port.dry_run(
                actor,
                org_id=org_id,
                project_id=project_id,
                architecture_id=architecture_id,
                archived=archived,
                base_revision=base_revision,
                ops=ops,
            )
        )

    async def replay(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        idempotency_key: str,
    ) -> SubmitOutcome | None:
        dto = await self._port.replay(
            actor,
            org_id=org_id,
            project_id=project_id,
            architecture_id=architecture_id,
            idempotency_key=idempotency_key,
        )
        return _outcome(dto) if dto is not None else None

    async def provenance(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        component_id: UUID,
    ) -> list[ProvenanceEntry]:
        records = await self._port.provenance(
            actor,
            org_id=org_id,
            project_id=project_id,
            architecture_id=architecture_id,
            component_id=component_id,
        )
        return [
            ProvenanceEntry(
                path=r.path,
                authority=r.authority,
                source=r.source,
                ref=r.ref,
                change_set_id=r.change_set_id,
                revision=r.revision,
                actor=r.actor,
                recorded_at=r.recorded_at,
            )
            for r in records
        ]


def _outcome(dto: ChangeSetOutcomeDTO) -> SubmitOutcome:
    return SubmitOutcome(
        applied=dto.applied,
        status=dto.status,
        http_status=dto.http_status,
        current_revision=dto.current_revision,
        revision=dto.revision,
        change_set_id=dto.change_set_id,
        temp_ids={**dto.component_ids, **dto.connection_ids},
        issues=dto.issues,
        error_code=dto.error_code,
        message=dto.message,
        details=dto.details,
        source_ref=dto.source_ref,
    )


__all__ = ["WarehouseChangeSubmitter"]

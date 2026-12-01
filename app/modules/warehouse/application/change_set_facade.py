"""``ChangeSetPort``: the canvas path into the change-set pipeline (people only, never agents).

A thin facade over :class:`ChangeSetService` so ``ui_schema`` can submit ops without importing the
warehouse application layer. Ops arrive as camelCase dicts (public or UUID ids, temp ids allowed),
origin is always ``canvas`` and the outcome carries the same HTTP status the change-set route uses.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from app.core.errors import OctopodaError
from app.modules.warehouse.application.dto import ApplyResult, ChangeScope
from app.modules.warehouse.application.serialization import decode_public_ids
from app.modules.warehouse.application.services import ChangeSetService
from app.modules.warehouse.domain.change_set import codes
from app.modules.warehouse.domain.change_set.envelope import ChangeSetRequest
from app.modules.warehouse.domain.change_set.ops import ChangeOp
from app.modules.warehouse.domain.value_objects import (
    ChangeOrigin,
    ChangeSetStatus,
    ChangeSource,
    GraphSubject,
)
from app.modules.warehouse.ports.inbound import ChangeSetOutcomeDTO, ProvenanceDTO
from app.shared.authz import ActorContext

_OPS = TypeAdapter(list[ChangeOp])
_CONFLICT_CODES = {codes.ERROR_STALE_REVISION, codes.ERROR_CONFLICT}


class ChangeSetFacade:
    def __init__(self, service: ChangeSetService) -> None:
        self._service = service

    async def submit(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        archived: bool,
        base_revision: int,
        ops: Sequence[dict[str, Any]],
        source_ref: str | None,
        idempotency_key: str,
    ) -> ChangeSetOutcomeDTO:
        request = _request(base_revision, ops, source_ref)
        result = await self._service.submit(
            actor,
            ChangeScope(
                org_id=org_id, project_id=project_id, architecture_id=architecture_id, archived=archived
            ),
            request,
            idempotency_key=idempotency_key,
        )
        return _outcome(result)

    async def dry_run(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        archived: bool,
        base_revision: int,
        ops: Sequence[dict[str, Any]],
    ) -> ChangeSetOutcomeDTO:
        report = await self._service.validate(
            actor,
            ChangeScope(
                org_id=org_id, project_id=project_id, architecture_id=architecture_id, archived=archived
            ),
            _request(base_revision, ops, None),
        )
        issues = tuple(_issue(issue) for issue in report.issues)
        stale = report.current_revision != base_revision
        blocking = [issue for issue in report.issues if issue.blocking]
        return ChangeSetOutcomeDTO(
            applied=False,
            status="validated" if report.ok else "rejected",
            http_status=409 if stale else (200 if report.ok else 400),
            current_revision=report.current_revision,
            issues=issues,
            error_code=codes.ERROR_STALE_REVISION if stale else (None if report.ok else blocking[0].code),
            message=(
                f"baseRevision {base_revision} is stale (head is {report.current_revision})"
                if stale
                else (blocking[0].message if blocking else None)
            ),
        )

    async def replay(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        idempotency_key: str,
    ) -> ChangeSetOutcomeDTO | None:
        result = await self._service.replay_by_key(
            actor,
            ChangeScope(org_id=org_id, project_id=project_id, architecture_id=architecture_id),
            idempotency_key,
        )
        return _outcome(result) if result is not None else None

    async def provenance(
        self,
        actor: ActorContext,
        *,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        component_id: UUID,
    ) -> list[ProvenanceDTO]:
        view = await self._service.component_view(
            actor,
            ChangeScope(org_id=org_id, project_id=project_id, architecture_id=architecture_id),
            component_id,
        )
        return [
            ProvenanceDTO(
                path=record.path,
                authority=record.authority.value,
                source=record.source,
                ref=record.ref,
                change_set_id=record.change_set_id,
                revision=record.revision,
                actor=record.actor.model_dump(mode="json", by_alias=True, exclude_none=True),
                recorded_at=record.recorded_at,
            )
            for record in sorted(view.provenance, key=lambda item: item.path)
            if record.subject_type == GraphSubject.COMPONENT
        ]


def _request(base_revision: int, ops: Sequence[dict[str, Any]], source_ref: str | None) -> ChangeSetRequest:
    try:
        parsed = _OPS.validate_python([decode_public_ids(op) for op in ops])
    except ValidationError as exc:
        raise OctopodaError(
            "The canvas produced an invalid operation",
            code=codes.ERROR_SCHEMA,
            status_code=422,
            details={"errors": exc.errors(include_url=False, include_input=False)},
        ) from exc
    return ChangeSetRequest(
        base_revision=base_revision,
        source=ChangeSource(component="canvas", ref=source_ref),
        ops=parsed,
        origin=ChangeOrigin.CANVAS,
    )


def _outcome(result: ApplyResult) -> ChangeSetOutcomeDTO:
    blocking = [issue for issue in result.issues if issue.blocking]
    if result.applied:
        status_code = 200
    elif result.status == ChangeSetStatus.CONFLICTED or result.error_code in _CONFLICT_CODES:
        status_code = 409
    else:
        status_code = 400
    return ChangeSetOutcomeDTO(
        applied=result.applied,
        status=result.status.value,
        http_status=status_code,
        current_revision=result.details.get("currentRevision") if not result.applied else result.revision,
        revision=result.revision,
        change_set_id=result.change_set.id,
        component_ids=dict(result.component_ids),
        connection_ids=dict(result.connection_ids),
        issues=tuple(_issue(issue) for issue in result.issues),
        error_code=result.error_code
        or (None if result.applied else (blocking[0].code if blocking else codes.ERROR_INVALID_OP)),
        message=None
        if result.applied
        else (blocking[0].message if blocking else f"The change set was {result.status.value}"),
        details={key: value for key, value in result.details.items() if key != "issues"},
        source_ref=result.change_set.source.ref if result.change_set.source else None,
    )


def _issue(issue: Any) -> dict[str, Any]:
    return dict(issue.model_dump(by_alias=True, mode="json", exclude_none=True))


__all__ = ["ChangeSetFacade"]

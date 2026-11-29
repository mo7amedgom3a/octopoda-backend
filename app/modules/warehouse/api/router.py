"""FastAPI APIRouter for the warehouse module (mounted under the API version prefix).

Handlers stay thin: parse, call one service method, map to the response schema. The one thing they
do beyond that is decide the HTTP status of a *stored* rejection: a rejected/conflicted change set
still has to be committed, so it is returned as a ``JSONResponse`` instead of being raised (raising
would roll the audit row back with the transaction).
"""

from typing import Annotated, Any

from fastapi import APIRouter, Header, Path, Query, Request, status
from fastapi.responses import JSONResponse

from app.api.deps import (
    ArchitectureContext,
    ChangeSetContext,
    ProposalContext,
    WarehouseServiceDep,
)
from app.core.errors import OctopodaError, error_envelope
from app.core.ids import IdPrefix, decode, encode
from app.modules.warehouse.api import schemas
from app.modules.warehouse.application.dto import (
    ApplyResult,
    ChangeScope,
    ComponentView,
    GraphView,
    ProposalView,
)
from app.modules.warehouse.application.serialization import public_ops
from app.modules.warehouse.domain.change_set import codes
from app.modules.warehouse.domain.entities import (
    ChangeSet,
    Component,
    Conflict,
    Connection,
    Proposal,
    ProvenanceRecord,
)
from app.modules.warehouse.domain.value_objects import (
    ChangeSetStatus,
    ConflictSide,
    GraphSubject,
)
from app.shared.pagination import DEFAULT_LIMIT, MAX_LIMIT

router = APIRouter(tags=["warehouse"])

LimitParam = Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Page size")]
ComponentPath = Annotated[str, Path(min_length=1, max_length=64, description="Component public id")]

CONFLICT_STATUSES = frozenset({ChangeSetStatus.CONFLICTED})

#: ``warehouse.change_sets.idempotency_key`` is ``varchar(255)``.
MAX_IDEMPOTENCY_KEY = 255


# --- change sets -------------------------------------------------------------------------------


@router.post(
    "/architectures/{architecture}/change-sets",
    response_model=schemas.ApplyResultOut,
    response_model_by_alias=True,
    summary="Submit a change set; applies atomically at baseRevision (Idempotency-Key required)",
    responses={
        400: {"description": "Rejected — see details.issues"},
        409: {"description": "Stale base revision, field conflict or idempotency mismatch"},
    },
)
async def submit_change_set(
    body: schemas.ChangeSetIn,
    resolved: ArchitectureContext,
    service: WarehouseServiceDep,
    request: Request,
    idempotency_key: Annotated[
        str | None,
        Header(alias="Idempotency-Key", description="Required; replay returns the original result"),
    ] = None,
) -> schemas.ApplyResultOut | JSONResponse:
    result = await service.submit(
        resolved.actor,
        _scope(resolved),
        body.to_domain(),
        idempotency_key=_idempotency_key(idempotency_key),
    )
    return _apply_response(request, result)


@router.post(
    "/architectures/{architecture}/change-sets/validate",
    response_model=schemas.ValidationReportOut,
    response_model_by_alias=True,
    summary="Dry-run a change set against the catalog and the head graph (nothing is persisted)",
)
async def validate_change_set(
    body: schemas.ChangeSetIn,
    resolved: ArchitectureContext,
    service: WarehouseServiceDep,
) -> schemas.ValidationReportOut:
    report = await service.validate(resolved.actor, _scope(resolved), body.to_domain())
    return schemas.ValidationReportOut(
        ok=report.ok,
        issues=[schemas.issue_out(issue) for issue in report.issues],
        current_revision=report.current_revision,
    )


@router.get(
    "/change-sets/{change_set}",
    response_model=schemas.ChangeSetOut,
    response_model_by_alias=True,
    summary="Read one change set: status, validation, applied revision, conflict paths",
)
async def get_change_set(resolved: ChangeSetContext, service: WarehouseServiceDep) -> schemas.ChangeSetOut:
    change_set = await service.get_change_set(resolved.actor, resolved.change_set)
    return _change_set(change_set)


@router.post(
    "/change-sets/{change_set}/resolve",
    response_model=schemas.ResolveOut,
    response_model_by_alias=True,
    summary="Resolve a field-authority conflict with mine or theirs (merge is not implemented)",
)
async def resolve_conflict(
    body: schemas.ResolveIn,
    resolved: ChangeSetContext,
    service: WarehouseServiceDep,
) -> schemas.ResolveOut:
    result = await service.resolve(
        resolved.actor,
        resolved.change_set,
        resolution=body.resolution,
        reason=body.reason,
    )
    return schemas.ResolveOut(
        resolution=result.resolution,
        conflicts=[_conflict(conflict) for conflict in result.conflicts],
        change_set_id=_encode_or_none(IdPrefix.CHANGE_SET, result.change_set_id),
        revision=result.revision,
    )


# --- graph ------------------------------------------------------------------------------------


@router.get(
    "/architectures/{architecture}/graph",
    response_model=schemas.GraphOut,
    response_model_by_alias=True,
    summary="Head graph: live components and connections at the current revision",
)
async def get_graph(resolved: ArchitectureContext, service: WarehouseServiceDep) -> schemas.GraphOut:
    view = await service.graph_view(resolved.actor, _scope(resolved))
    return _graph(view)


@router.get(
    "/architectures/{architecture}/components/{component}",
    response_model=schemas.ComponentRecordOut,
    response_model_by_alias=True,
    summary="One component record with per-path provenance",
)
async def get_component(
    resolved: ArchitectureContext,
    service: WarehouseServiceDep,
    component: ComponentPath,
) -> schemas.ComponentRecordOut:
    component_id = _decode_or_404(component, IdPrefix.COMPONENT, "Component")
    view = await service.component_view(resolved.actor, _scope(resolved), component_id)
    return _component_record(view)


# --- proposals --------------------------------------------------------------------------------


@router.get(
    "/architectures/{architecture}/proposals",
    response_model=schemas.ProposalPageOut,
    response_model_by_alias=True,
    summary="List proposals for an architecture (newest first)",
)
async def list_proposals(
    resolved: ArchitectureContext,
    service: WarehouseServiceDep,
    *,
    limit: LimitParam = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> schemas.ProposalPageOut:
    page = await service.list_proposals(resolved.actor, _scope(resolved), cursor=cursor, limit=limit)
    return schemas.ProposalPageOut(
        data=[_proposal(proposal) for proposal in page.data],
        next_cursor=page.next_cursor,
    )


@router.post(
    "/architectures/{architecture}/proposals",
    response_model=schemas.ProposalCreatedOut,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
    summary="Propose a change set: validated and stored, never applied",
    responses={400: {"description": "The change set is not valid; nothing was stored"}},
)
async def create_proposal(
    body: schemas.ProposalIn,
    resolved: ArchitectureContext,
    service: WarehouseServiceDep,
) -> schemas.ProposalCreatedOut:
    view = await service.propose(
        resolved.actor,
        _scope(resolved),
        body.to_request(),
        title=body.title,
        rationale=body.rationale,
    )
    return _proposal_created(view)


@router.get(
    "/proposals/{proposal}",
    response_model=schemas.ProposalOut,
    response_model_by_alias=True,
    summary="Read one proposal with its diff, impact and validation",
)
async def get_proposal(resolved: ProposalContext, service: WarehouseServiceDep) -> schemas.ProposalOut:
    view = await service.get_proposal(resolved.actor, resolved.proposal)
    return _proposal(view.proposal)


@router.post(
    "/proposals/{proposal}/accept",
    response_model=schemas.ProposalDecisionOut,
    response_model_by_alias=True,
    summary="Accept a proposal and apply it (people only; stale base is a 409)",
)
async def accept_proposal(
    resolved: ProposalContext, service: WarehouseServiceDep, request: Request
) -> schemas.ProposalDecisionOut | JSONResponse:
    result = await service.accept(resolved.actor, resolved.proposal)
    if not result.applied:  # a unique-index race: the outcome still has to be committed
        return _failure_response(request, result)
    return schemas.ProposalDecisionOut(
        proposal=_proposal(resolved.proposal),
        change_set=_change_set(result.change_set),
        revision=result.revision,
    )


@router.post(
    "/proposals/{proposal}/reject",
    response_model=schemas.ProposalOut,
    response_model_by_alias=True,
    summary="Reject a proposal with a reason (people only); the change set is kept for audit",
)
async def reject_proposal(
    body: schemas.RejectIn,
    resolved: ProposalContext,
    service: WarehouseServiceDep,
) -> schemas.ProposalOut:
    proposal = await service.reject(resolved.actor, resolved.proposal, reason=body.reason)
    return _proposal(proposal)


# --- responses ---------------------------------------------------------------------------------


def _apply_response(request: Request, result: ApplyResult) -> schemas.ApplyResultOut | JSONResponse:
    if result.applied:
        id_map = {temp: encode(IdPrefix.COMPONENT, subject) for temp, subject in result.component_ids.items()}
        id_map.update(
            {temp: encode(IdPrefix.EDGE, subject) for temp, subject in result.connection_ids.items()}
        )
        return schemas.ApplyResultOut(
            change_set=_change_set(result.change_set),
            revision=result.revision,
            id_map=id_map,
        )
    return _failure_response(request, result)


def _failure_response(request: Request, result: ApplyResult) -> JSONResponse:
    """The stored-rejection body: same envelope as the exception handler, but the row commits."""
    details: dict[str, Any] = dict(result.details)
    if result.issues:
        details["issues"] = [
            schemas.issue_out(issue).model_dump(by_alias=True, mode="json") for issue in result.issues
        ]
    if result.conflicts:
        details["conflicts"] = [
            _conflict(conflict).model_dump(by_alias=True, mode="json") for conflict in result.conflicts
        ]
    details.setdefault("changeSetId", encode(IdPrefix.CHANGE_SET, result.change_set.id))
    return JSONResponse(
        status_code=_failure_status(result),
        content=error_envelope(
            request,
            result.error_code or codes.ERROR_INVALID_OP,
            _failure_message(result),
            paths=[issue.path for issue in result.issues if issue.blocking and issue.path],
            details=details,
        ),
    )


def _failure_status(result: ApplyResult) -> int:
    if result.status in CONFLICT_STATUSES:
        return status.HTTP_409_CONFLICT
    if result.error_code in {codes.ERROR_STALE_REVISION, codes.ERROR_CONFLICT}:
        return status.HTTP_409_CONFLICT
    return status.HTTP_400_BAD_REQUEST


def _failure_message(result: ApplyResult) -> str:
    blocking = [issue for issue in result.issues if issue.blocking]
    if blocking:
        return blocking[0].message
    if result.status == ChangeSetStatus.CONFLICTED:
        return "The change set conflicts with a field owned by another writer"
    return f"The change set was {result.status.value}"


def _change_set(change_set: ChangeSet) -> schemas.ChangeSetOut:
    return schemas.ChangeSetOut(
        id=encode(IdPrefix.CHANGE_SET, change_set.id),
        org_id=encode(IdPrefix.ORGANIZATION, change_set.org_id),
        project_id=encode(IdPrefix.PROJECT, change_set.project_id),
        architecture_id=encode(IdPrefix.ARCHITECTURE, change_set.architecture_id),
        base_revision=change_set.base_revision,
        applied_revision=change_set.applied_revision,
        origin=change_set.origin,
        actor=_actor(change_set.actor),
        source=schemas.SourceOut(
            component=change_set.source.component,
            version=change_set.source.version,
            ref=change_set.source.ref,
        ),
        ops=public_ops(change_set.ops),
        status=change_set.status,
        validation=schemas.validation_out(change_set.validation),
        conflict_paths=list(change_set.conflict_paths),
        rejection_reason=change_set.rejection_reason,
        superseded_by=_encode_or_none(IdPrefix.CHANGE_SET, change_set.superseded_by),
        created_at=change_set.created_at,
        validated_at=change_set.validated_at,
        applied_at=change_set.applied_at,
    )


def _graph(view: GraphView) -> schemas.GraphOut:
    return schemas.GraphOut(
        architecture_id=encode(IdPrefix.ARCHITECTURE, view.architecture_id),
        revision=view.revision,
        components=[_component(component) for component in view.components],
        connections=[_edge(connection) for connection in view.connections],
    )


def _component(component: Component) -> schemas.ComponentOut:
    return schemas.ComponentOut(
        id=encode(IdPrefix.COMPONENT, component.id),
        handle=component.handle,
        name=component.name,
        kind=component.resource_type_key,
        canonical_kind=component.canonical_kind_id,
        category=component.category,
        parent_id=_encode_or_none(IdPrefix.COMPONENT, component.parent_id),
        owned_by_id=_encode_or_none(IdPrefix.COMPONENT, component.owned_by_id),
        overrides=component.overrides,
        tags=component.tags,
        ownership=component.ownership.model_dump(by_alias=True, mode="json")
        if component.ownership is not None
        else None,
        source_refs=[ref.model_dump(by_alias=True, mode="json") for ref in component.source_refs],
        lifecycle=component.lifecycle,
        created_revision=component.created_revision,
        updated_revision=component.updated_revision,
        created_at=component.created_at,
        updated_at=component.updated_at,
    )


def _component_record(view: ComponentView) -> schemas.ComponentRecordOut:
    base = _component(view.component)
    return schemas.ComponentRecordOut(
        **base.model_dump(),
        provenance=[_provenance(record) for record in view.provenance],
    )


def _edge(connection: Connection) -> schemas.EdgeOut:
    return schemas.EdgeOut(
        id=encode(IdPrefix.EDGE, connection.id),
        from_id=encode(IdPrefix.COMPONENT, connection.from_component_id),
        to_id=encode(IdPrefix.COMPONENT, connection.to_component_id),
        intent=connection.intent,
        protocol=connection.protocol,
        port=connection.port,
        actions=list(connection.actions),
        config=connection.config,
        lifecycle=connection.lifecycle,
        created_revision=connection.created_revision,
        updated_revision=connection.updated_revision,
    )


def _provenance(record: ProvenanceRecord) -> schemas.ProvenanceOut:
    return schemas.ProvenanceOut(
        path=record.path,
        authority=record.authority.value,
        source=record.source,
        ref=record.ref,
        change_set_id=encode(IdPrefix.CHANGE_SET, record.change_set_id),
        revision=record.revision,
        actor=_actor(record.actor),
        recorded_at=record.recorded_at,
    )


def _conflict(conflict: Conflict) -> schemas.ConflictOut:
    prefix = IdPrefix.COMPONENT if conflict.subject_type == GraphSubject.COMPONENT else IdPrefix.EDGE
    return schemas.ConflictOut(
        id=encode(IdPrefix.CONFLICT, conflict.id),
        change_set_id=encode(IdPrefix.CHANGE_SET, conflict.change_set_id),
        subject_type=conflict.subject_type.value,
        subject_id=encode(prefix, conflict.subject_id),
        path=conflict.path,
        conflict_type=conflict.conflict_type.value,
        ours=_side(conflict.ours),
        theirs=_side(conflict.theirs),
        status=conflict.status.value,
        resolution=conflict.resolution.value if conflict.resolution is not None else None,
        resolution_change_set_id=_encode_or_none(IdPrefix.CHANGE_SET, conflict.resolution_change_set_id),
        expires_at=conflict.expires_at,
    )


def _side(side: ConflictSide) -> schemas.ConflictSideOut:
    return schemas.ConflictSideOut(
        value=side.value,
        authority=side.authority.value,
        source=side.source,
        ref=side.ref,
        at=side.at,
        revision=side.revision,
    )


def _proposal(proposal: Proposal) -> schemas.ProposalOut:
    return schemas.ProposalOut(
        id=encode(IdPrefix.PROPOSAL, proposal.id),
        architecture_id=encode(IdPrefix.ARCHITECTURE, proposal.architecture_id),
        change_set_id=encode(IdPrefix.CHANGE_SET, proposal.change_set_id),
        title=proposal.title,
        rationale=proposal.rationale,
        created_by=_actor(proposal.created_by),
        client=proposal.client,
        status=proposal.status,
        diff=schemas.ProposalDiffOut(
            added=proposal.diff.added,
            changed=proposal.diff.changed,
            removed=proposal.diff.removed,
            renamed=proposal.diff.renamed,
        ),
        impact=schemas.ProposalImpactOut(
            blast_radius=proposal.impact.blast_radius,
            cost_delta_cents=proposal.impact.cost_delta_cents,
            findings_delta=proposal.impact.findings_delta,
            notes=proposal.impact.notes,
        ),
        decided_by=_encode_or_none(IdPrefix.USER, proposal.decided_by),
        decided_at=proposal.decided_at,
        decision_reason=proposal.decision_reason,
        expires_at=proposal.expires_at,
        created_at=proposal.created_at,
        updated_at=proposal.updated_at,
    )


def _proposal_created(view: ProposalView) -> schemas.ProposalCreatedOut:
    return schemas.ProposalCreatedOut(
        proposal=_proposal(view.proposal), change_set=_change_set(view.change_set)
    )


def _actor(actor: Any) -> schemas.ActorOut:
    return schemas.ActorOut(
        type=actor.type.value if hasattr(actor.type, "value") else str(actor.type),
        id=actor.id,
        name=actor.name,
        client=actor.client,
    )


# --- request helpers ---------------------------------------------------------------------------


def _scope(resolved: Any) -> ChangeScope:
    return ChangeScope(
        org_id=resolved.actor.org_id,
        project_id=resolved.project.id,
        architecture_id=resolved.architecture.id,
        archived=resolved.architecture.archived_at is not None,
    )


def _idempotency_key(value: str | None) -> str:
    if value is None or not value.strip():
        raise OctopodaError(
            "The Idempotency-Key header is required",
            code=codes.ERROR_SCHEMA,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            paths=["Idempotency-Key"],
        )
    cleaned = value.strip()
    if len(cleaned) > MAX_IDEMPOTENCY_KEY:
        raise OctopodaError(
            "The Idempotency-Key header must be at most 255 characters",
            code=codes.ERROR_SCHEMA,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            paths=["Idempotency-Key"],
        )
    return cleaned


def _decode_or_404(value: str, prefix: IdPrefix, what: str) -> Any:
    try:
        return decode(value, prefix)
    except ValueError as exc:
        raise OctopodaError(
            f"{what} not found",
            code=codes.ERROR_NOT_FOUND,
            status_code=status.HTTP_404_NOT_FOUND,
        ) from exc


def _encode_or_none(prefix: IdPrefix, value: Any) -> str | None:
    return None if value is None else encode(prefix, value)

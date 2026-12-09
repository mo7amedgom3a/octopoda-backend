"""FastAPI routes for evidence: start/read a scan, read findings and the cost estimate.

Handlers stay thin: the architecture/run context resolves the tenant, one service method runs the
use case, and the response schema renders public ids. A scan is work-starting, so its POST requires
an ``Idempotency-Key`` and returns ``202`` before the runner starts.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Path, Query, Response, status
from fastapi.responses import RedirectResponse

from app.api.deps import (
    AppSettings,
    ArchitectureContext,
    FindingContext,
    FindingServiceDep,
    ProjectContext,
    ProposalContext,
    ProposalImpactServiceDep,
    QuickCheckServiceDep,
    ReadServiceDep,
    RunContext,
    RunServiceDep,
    ScanPolicyServiceDep,
    ScanTerminalTicketServiceDep,
)
from app.core.db.unit_of_work import WriteSession
from app.core.errors import NotFoundError
from app.core.ids import IdPrefix, decode, encode
from app.modules.evidence.api import schemas
from app.modules.evidence.application.policy import ERROR_NOT_FOUND, require_run
from app.shared.vocabulary import Severity

router = APIRouter(tags=["evidence"])

IdempotencyKey = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
        description="Same key + same version replays the run; a different request is a 409",
    ),
]


@router.post(
    "/architectures/{architecture}/versions/{version}/runs",
    response_model=schemas.RunOut,
    response_model_by_alias=True,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a baseline scan for a version (engineer+; Idempotency-Key required)",
)
async def start_run(  # noqa: PLR0917 - one parameter per HTTP input
    ctx: ArchitectureContext,
    service: RunServiceDep,
    read: ReadServiceDep,
    session: WriteSession,
    idempotency_key: IdempotencyKey,
    version: str,
) -> schemas.RunOut:
    version_id = _version(version)
    run = await service.start(
        ctx.actor,
        project_id=ctx.project.id,
        architecture_id=ctx.architecture.id,
        version_id=version_id,
        idempotency_key=idempotency_key,
    )
    await session.commit()  # the workflow/runner loads the run in its own session
    await service.enqueue(run)
    return schemas.RunOut.of(await read.run_view(ctx.actor, run))


@router.get(
    "/runs/{run}",
    response_model=schemas.RunOut,
    response_model_by_alias=True,
    summary="Read a scan run: status, steps and evidence summary",
)
async def get_run(context: RunContext, read: ReadServiceDep) -> schemas.RunOut:
    return schemas.RunOut.of(await read.run_view(context.actor, context.run))


@router.post(
    "/runs/{run}/terminal-ticket",
    response_model=schemas.ScanTerminalTicketOut,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
    summary="Mint a single-use terminal ticket for a live scan sandbox (engineer+)",
)
async def create_run_terminal_ticket(
    context: RunContext,
    service: ScanTerminalTicketServiceDep,
) -> schemas.ScanTerminalTicketOut:
    """The browser opens the returned path with `ticket.<jwt>` as a WebSocket subprotocol."""
    require_run(context.actor)
    return schemas.ScanTerminalTicketOut.of(service.issue(actor=context.actor, run=context.run))


@router.get(
    "/architectures/{architecture}/findings",
    response_model=schemas.FindingPageOut,
    response_model_by_alias=True,
    summary="Findings for a version (latest completed run when version is omitted)",
)
async def list_findings(  # noqa: PLR0917 - one parameter per HTTP input
    ctx: ArchitectureContext,
    read: ReadServiceDep,
    version: str | None = None,
    severity: Severity | None = None,
    cursor: str | None = None,
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
) -> schemas.FindingPageOut:
    page = await read.findings(
        ctx.actor,
        project_id=ctx.project.id,
        architecture_id=ctx.architecture.id,
        version_id=_version(version) if version else None,
        severity=severity,
        cursor=cursor,
        limit=limit,
    )
    return schemas.FindingPageOut.of(page)


@router.get(
    "/architectures/{architecture}/findings/delta",
    response_model=schemas.FindingsDeltaOut,
    response_model_by_alias=True,
    summary="New and fixed findings between two versions (by stable fingerprint)",
)
async def findings_delta(
    ctx: ArchitectureContext,
    read: ReadServiceDep,
    from_ref: Annotated[str, Query(alias="from", min_length=1, max_length=64)],
    to_ref: Annotated[str, Query(alias="to", min_length=1, max_length=64)],
) -> schemas.FindingsDeltaOut:
    base, head, delta = await read.delta(
        ctx.actor,
        project_id=ctx.project.id,
        architecture_id=ctx.architecture.id,
        base_ref=from_ref,
        head_ref=to_ref,
    )
    return schemas.FindingsDeltaOut.of(base, head, delta)


@router.get(
    "/architectures/{architecture}/checks",
    response_model=schemas.QuickChecksOut,
    response_model_by_alias=True,
    summary="Quick security checks on the live graph (or a proposal's graph); instant, not stored",
)
async def quick_checks(
    ctx: ArchitectureContext,
    service: QuickCheckServiceDep,
    proposal: Annotated[str | None, Query(description="Check this proposal's result (`prp_…`)")] = None,
) -> schemas.QuickChecksOut:
    if proposal is None:
        report = await service.head(ctx.actor, ctx.architecture.id)
    else:
        try:
            proposal_id = decode(proposal, IdPrefix.PROPOSAL)
        except ValueError as exc:
            raise NotFoundError("Proposal not found", code=ERROR_NOT_FOUND) from exc
        report = await service.proposal(ctx.actor, ctx.architecture.id, proposal_id)
    return schemas.QuickChecksOut.of(report)


@router.get(
    "/architectures/{architecture}/estimate",
    response_model=schemas.EstimateOut,
    response_model_by_alias=True,
    summary="Latest cost estimate for a version (latest across versions when omitted)",
)
async def get_estimate(
    ctx: ArchitectureContext,
    read: ReadServiceDep,
    version: str | None = None,
) -> schemas.EstimateOut:
    view = await read.estimate(
        ctx.actor,
        project_id=ctx.project.id,
        architecture_id=ctx.architecture.id,
        version_id=_version(version) if version else None,
    )
    return schemas.EstimateOut.of(view)


@router.get(
    "/runs/{run}/artifacts/{name}",
    response_class=Response,
    summary="Download a sanitized raw tool artifact (local stream or presigned redirect)",
)
async def get_artifact(
    context: RunContext,
    read: ReadServiceDep,
    name: Annotated[str, Path(min_length=1, max_length=64, pattern=r"^[a-z0-9_.-]+$")],
) -> Response:
    # The replay log is small and read by the browser itself (a redirect to object storage would
    # need CORS there); tool reports may be large, so they redirect to a presigned URL.
    data, url = await read.artifact(context.actor, context.run, name, redirect=not name.endswith(".log"))
    if url is not None:
        return RedirectResponse(url, status_code=status.HTTP_307_TEMPORARY_REDIRECT)
    assert data is not None  # noqa: S101 - the service returns bytes or a URL
    return Response(
        content=data,
        media_type="text/plain; charset=utf-8" if name.endswith(".log") else "application/json",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get(
    "/proposals/{proposal}/impact",
    response_model=schemas.ProposalImpactOut,
    response_model_by_alias=True,
    summary="Cost delta between the live graph and a proposal's planned graph",
)
async def proposal_impact(
    context: ProposalContext,
    service: ProposalImpactServiceDep,
) -> schemas.ProposalImpactOut:
    view = await service.impact(context.actor, context.proposal.id)
    return schemas.ProposalImpactOut(
        proposal_id=encode(IdPrefix.PROPOSAL, context.proposal.id),
        architecture_id=encode(IdPrefix.ARCHITECTURE, view.architecture_id),
        base_revision=view.base_revision,
        current_total_cents=view.current_total_cents,
        proposed_total_cents=view.proposed_total_cents,
        cost_delta_cents=view.cost_delta_cents,
        findings_delta=view.findings_delta,
        findings_delta_status=view.findings_delta_status,
        notes=list(view.notes),
    )


@router.get(
    "/findings/{finding}",
    response_model=schemas.FindingOut,
    response_model_by_alias=True,
    summary="Read one finding, including its active waiver",
)
async def get_finding(context: FindingContext) -> schemas.FindingOut:
    return schemas.FindingOut.of(context.finding, context.waiver)


@router.post(
    "/findings/{finding}/waive",
    response_model=schemas.FindingOut,
    response_model_by_alias=True,
    summary="Waive a finding with a reason and optional expiry (engineer+)",
)
async def waive_finding(
    context: FindingContext,
    service: FindingServiceDep,
    session: WriteSession,
    body: schemas.WaiveFindingIn,
) -> schemas.FindingOut:
    waiver = await service.waive(
        context.actor,
        context.finding,
        reason=body.reason,
        expires_at=body.expires_at,
    )
    await session.commit()
    return schemas.FindingOut.of(context.finding, waiver)


@router.delete(
    "/findings/{finding}/waiver",
    response_model=schemas.FindingOut,
    response_model_by_alias=True,
    summary="Revoke a finding's active waiver (engineer+)",
)
async def revoke_waiver(
    context: FindingContext,
    service: FindingServiceDep,
    session: WriteSession,
) -> schemas.FindingOut:
    finding = await service.revoke_waiver(context.actor, context.finding)
    await session.commit()
    return schemas.FindingOut.of(finding)


@router.post(
    "/findings/{finding}/fix",
    response_model=schemas.ProposalRefOut,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
    summary="Propose a fix as a warehouse proposal (engineer+; Idempotency-Key required)",
)
async def fix_finding(
    context: FindingContext,
    service: FindingServiceDep,
    session: WriteSession,
    idempotency_key: IdempotencyKey,
    body: schemas.FixFindingIn,
) -> schemas.ProposalRefOut:
    reference = await service.fix(
        context.actor,
        context.finding,
        title=body.title,
        ops=body.ops,
        idempotency_key=idempotency_key,
    )
    await session.commit()
    return schemas.ProposalRefOut(
        proposal_id=encode(IdPrefix.PROPOSAL, reference.proposal_id),
        change_set_id=encode(IdPrefix.CHANGE_SET, reference.change_set_id),
    )


@router.get(
    "/projects/{project}/scan-policy",
    response_model=schemas.ScanPolicyOut,
    response_model_by_alias=True,
    summary="The project's scan policy (auto-scan on version creation; off by default)",
)
async def get_scan_policy(
    ctx: ProjectContext, service: ScanPolicyServiceDep, settings: AppSettings
) -> schemas.ScanPolicyOut:
    policy = await service.get(ctx.actor, ctx.project.id)
    return schemas.ScanPolicyOut.of(
        policy, quiet_seconds=settings.evidence_auto_scan_quiet_seconds, stored=policy.updated_by is not None
    )


@router.put(
    "/projects/{project}/scan-policy",
    response_model=schemas.ScanPolicyOut,
    response_model_by_alias=True,
    summary="Opt the project in or out of auto-scan on version creation (admin+)",
)
async def put_scan_policy(
    ctx: ProjectContext,
    service: ScanPolicyServiceDep,
    settings: AppSettings,
    session: WriteSession,
    body: schemas.ScanPolicyIn,
) -> schemas.ScanPolicyOut:
    policy = await service.update(ctx.actor, ctx.project.id, auto_scan=body.auto_scan)
    await session.commit()
    return schemas.ScanPolicyOut.of(
        policy, quiet_seconds=settings.evidence_auto_scan_quiet_seconds, stored=True
    )


def _version(value: str) -> UUID:
    try:
        return decode(value, IdPrefix.VERSION)
    except ValueError as exc:
        raise NotFoundError("Version not found", code=ERROR_NOT_FOUND) from exc

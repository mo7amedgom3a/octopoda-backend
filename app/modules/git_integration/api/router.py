"""Git integration routes.

Public (signature/state-verified): the GitHub App setup callback and, from phase 2, its webhooks.
Everything else is tenant-scoped: bind a repository to an architecture, pull it ("sync") into a
proposal + repository-scan evidence, and read the PR comment.
"""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse

from app.api.deps import (
    ArchitectureContext,
    GitExportRunnerDep,
    GitServiceDep,
    OrgContext,
    PrincipalDep,
    RangeCommentServiceDep,
    ResolvedArchitecture,
    WebhookServiceDep,
)
from app.core.db.unit_of_work import WriteSession
from app.core.errors import OctopodaError
from app.core.ids import IdPrefix, decode, encode
from app.modules.git_integration.api import schemas
from app.modules.git_integration.application.export import start_export
from app.modules.git_integration.application.policy import not_found
from app.modules.git_integration.application.services import ArchitectureRef

router = APIRouter(tags=["git"])

IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=255)]


def _scope(ctx: ResolvedArchitecture) -> ArchitectureRef:
    return ArchitectureRef(
        org_id=ctx.project.org_id,
        project_id=ctx.project.id,
        architecture_id=ctx.architecture.id,
        slug=ctx.architecture.slug,
    )


def _public_id(value: str, prefix: IdPrefix, what: str) -> UUID:
    try:
        return decode(value, prefix)
    except ValueError as exc:
        raise not_found(what) from exc


def _sync_id(value: str) -> UUID:
    return _public_id(value, IdPrefix.JOB, "Sync")


# --- public: the GitHub App setup callback --------------------------------------------------------


@router.get(
    "/git/setup",
    summary="GitHub App setup callback (public: signed, single-use state)",
    response_class=Response,
    responses={
        302: {"description": "The browser is sent back to the studio"},
        200: {"description": "No redirect UI configured: the installation id is returned"},
    },
)
async def github_setup(
    service: GitServiceDep,
    session: WriteSession,
    installation_id: Annotated[str | None, Query(alias="installation_id", max_length=32)] = None,
    setup_action: Annotated[str | None, Query(alias="setup_action", max_length=32)] = None,
    state: Annotated[str | None, Query(max_length=2000)] = None,
) -> Response:
    """GitHub redirects the browser here after an install. No session: the signed state names the
    org, project and architecture, and is consumed exactly once."""
    del setup_action  # 'install' and 'update' take the same path; the webhook keeps scope fresh
    if not installation_id or not state:
        return _setup_response(service, error="OCTO_GIT_400_INSTALL_STATE")
    try:
        completion = await service.complete_install(external_id=installation_id, state_token=state)
    except OctopodaError as exc:
        await session.rollback()
        return _setup_response(service, error=exc.code)
    await session.commit()
    return _setup_response(
        service,
        body={"installation": encode(IdPrefix.GIT_INSTALLATION, completion.installation.id)},
        redirect=completion.redirect_url,
    )


def _setup_response(
    service: GitServiceDep,
    body: dict[str, Any] | None = None,
    *,
    redirect: str | None = None,
    error: str | None = None,
) -> Response:
    target = service.setup_error_redirect(error) if error is not None else redirect
    if target:
        return RedirectResponse(target, status_code=status.HTTP_302_FOUND)
    if error is not None:
        return JSONResponse({"error": {"code": error}}, status_code=status.HTTP_400_BAD_REQUEST)
    return JSONResponse(body or {}, status_code=status.HTTP_200_OK)


# --- public: GitHub webhooks ----------------------------------------------------------------------


@router.post(
    "/adapters/github/events",
    summary="GitHub App webhook (public: HMAC-SHA256, delivery-id deduplicated)",
    response_class=Response,
    responses={
        202: {"description": "Accepted, ignored or already delivered"},
        400: {"description": "Signed but not a payload this module understands"},
        401: {"description": "Bad signature"},
        404: {"description": "No GitHub App is configured"},
        413: {"description": "Payload too large"},
        429: {"description": "Too many deliveries for this installation"},
    },
)
async def github_events(
    request: Request,
    *,
    service: WebhookServiceDep,
    session: WriteSession,
    event: Annotated[str | None, Header(alias="X-GitHub-Event", max_length=64)] = None,
    delivery: Annotated[str | None, Header(alias="X-GitHub-Delivery", max_length=128)] = None,
    signature: Annotated[str | None, Header(alias="X-Hub-Signature-256", max_length=256)] = None,
) -> Response:
    body = await request.body()
    outcome = await service.receive(
        event=event or "",
        delivery=delivery or "",
        signature=signature,
        body=body,
    )
    await session.commit()  # the sync rows the handler may enqueue must be visible to the job
    service.enqueue(outcome.syncs)
    headers = {"Retry-After": str(outcome.retry_after)} if outcome.retry_after else None
    return JSONResponse(
        {"status": outcome.status, "delivery": outcome.delivery_id.hex if outcome.delivery_id else None},
        status_code=outcome.http_status,
        headers=headers,
    )


# --- sources, installations and binding -----------------------------------------------------------


@router.get(
    "/git/sources",
    response_model=schemas.SourcesOut,
    response_model_by_alias=True,
    summary="Repositories each source can serve (mock fixtures; GitHub lists per installation)",
)
async def list_sources(_principal: PrincipalDep, service: GitServiceDep) -> schemas.SourcesOut:
    return schemas.SourcesOut(
        providers=await service.available(), github_configured=service.github_configured
    )


@router.post(
    "/architectures/{architecture}/git/connect-url",
    response_model=schemas.InstallUrlOut,
    response_model_by_alias=True,
    summary="The GitHub App install URL for this architecture (admin)",
)
async def connect_url(ctx: ArchitectureContext, service: GitServiceDep) -> schemas.InstallUrlOut:
    started = await service.start_install(ctx.actor, _scope(ctx))
    return schemas.InstallUrlOut(url=started.url, expires_at=started.expires_at)


@router.get(
    "/orgs/{org}/git/installations",
    response_model=schemas.InstallationListOut,
    response_model_by_alias=True,
    summary="The org's GitHub App installations and how many repositories are bound (admin)",
)
async def list_installations(ctx: OrgContext, service: GitServiceDep) -> schemas.InstallationListOut:
    views = await service.list_installations(ctx)
    return schemas.InstallationListOut(data=[schemas.InstallationOut.of(view) for view in views])


@router.get(
    "/orgs/{org}/git/installations/{installation}/repositories",
    response_model=schemas.InstallableRepositoryListOut,
    response_model_by_alias=True,
    summary="Repositories the installation can see, for the picker (admin)",
)
async def installation_repositories(
    ctx: OrgContext, installation: str, service: GitServiceDep
) -> schemas.InstallableRepositoryListOut:
    found = await service.installation_repositories(
        ctx, _public_id(installation, IdPrefix.GIT_INSTALLATION, "GitHub installation")
    )
    return schemas.InstallableRepositoryListOut(
        data=[schemas.InstallableRepositoryOut.of(repository) for repository in found]
    )


@router.post(
    "/architectures/{architecture}/git/repository",
    response_model=schemas.RepositoryOut,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
    summary="Bind a repository to this architecture (admin)",
)
async def connect_repository(
    ctx: ArchitectureContext, body: schemas.ConnectIn, service: GitServiceDep
) -> schemas.RepositoryOut:
    repository = await service.connect(
        ctx.actor,
        _scope(ctx),
        provider=body.provider,
        full_name=body.full_name,
        branch=body.branch,
        root_path=body.root_path,
        root_paths=body.root_paths,
        branches=body.branches,
        installation=body.installation,
    )
    return schemas.RepositoryOut.of(repository)


@router.get(
    "/architectures/{architecture}/git/repository",
    response_model=schemas.RepositoryOut,
    response_model_by_alias=True,
    summary="The repository bound to this architecture",
)
async def get_repository(ctx: ArchitectureContext, service: GitServiceDep) -> schemas.RepositoryOut:
    return schemas.RepositoryOut.of(await service.binding(ctx.actor, _scope(ctx)))


@router.delete(
    "/architectures/{architecture}/git/repository",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Disconnect the repository (history is kept)",
)
async def disconnect_repository(ctx: ArchitectureContext, service: GitServiceDep) -> Response:
    await service.disconnect(ctx.actor, _scope(ctx))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- two-way sync ---------------------------------------------------------------------------------


@router.get(
    "/architectures/{architecture}/git/state",
    response_model=schemas.SyncStateOut,
    response_model_by_alias=True,
    summary="Where the platform and the repository stand (in sync, ahead, diverged)",
)
async def get_sync_state(ctx: ArchitectureContext, service: GitServiceDep) -> schemas.SyncStateOut:
    return schemas.SyncStateOut.of(await service.sync_state(ctx.actor, _scope(ctx)))


@router.patch(
    "/architectures/{architecture}/git/repository",
    response_model=schemas.RepositoryOut,
    response_model_by_alias=True,
    summary="Change the two-way sync settings: auto-push, auto-apply, managed folder (admin)",
)
async def update_sync_settings(
    ctx: ArchitectureContext, body: schemas.SyncSettingsIn, service: GitServiceDep
) -> schemas.RepositoryOut:
    repository = await service.update_sync_settings(
        ctx.actor,
        _scope(ctx),
        auto_push=body.auto_push,
        auto_apply=body.auto_apply,
        managed_path=body.managed_path,
    )
    return schemas.RepositoryOut.of(repository)


@router.post(
    "/architectures/{architecture}/git/exports",
    response_model=schemas.ExportAcceptedOut,
    response_model_by_alias=True,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Push now: render the head version into the managed folder and open/update the sync PR",
)
async def push_now(
    ctx: ArchitectureContext, service: GitServiceDep, exporter: GitExportRunnerDep
) -> schemas.ExportAcceptedOut:
    repository = await service.require_export(ctx.actor, _scope(ctx))
    start_export(exporter, repository.org_id, repository.id, actor=ctx.actor.actor)
    return schemas.ExportAcceptedOut(architecture_id=encode(IdPrefix.ARCHITECTURE, ctx.architecture.id))


# --- onboarding -----------------------------------------------------------------------------------


@router.post(
    "/architectures/{architecture}/git/onboarding",
    response_model=schemas.OnboardingOut,
    response_model_by_alias=True,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Onboard the bound repository: import its Terraform or design from it, then assess",
)
async def start_onboarding(
    ctx: ArchitectureContext,
    service: GitServiceDep,
    session: WriteSession,
    idempotency_key: IdempotencyKey,
) -> schemas.OnboardingOut:
    onboarding, replayed = await service.start_onboarding(
        ctx.actor, _scope(ctx), idempotency_key=idempotency_key
    )
    await session.commit()  # the job loads the row in its own session
    if not replayed:
        service.run_onboarding(onboarding)
    return schemas.OnboardingOut.of(onboarding)


@router.get(
    "/architectures/{architecture}/git/onboarding",
    response_model=schemas.OnboardingOut,
    response_model_by_alias=True,
    summary="The latest onboarding of the bound repository (advances one waiting on the choices)",
)
async def get_onboarding(ctx: ArchitectureContext, service: GitServiceDep) -> schemas.OnboardingOut:
    return schemas.OnboardingOut.of(await service.latest_onboarding(ctx.actor, _scope(ctx)))


# --- syncs ----------------------------------------------------------------------------------------


@router.post(
    "/architectures/{architecture}/git/syncs",
    response_model=schemas.SyncOut,
    response_model_by_alias=True,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Pull the bound repository: scan + plan in the sandbox, import as a proposal (Idempotency-Key)",
)
async def start_sync(
    ctx: ArchitectureContext,
    body: schemas.StartSyncIn,
    service: GitServiceDep,
    session: WriteSession,
    idempotency_key: IdempotencyKey,
) -> schemas.SyncOut:
    ci_sync, replayed = await service.start_sync(
        ctx.actor, _scope(ctx), branch=body.branch, idempotency_key=idempotency_key
    )
    await session.commit()  # the job loads the row in its own session
    if not replayed:
        service.enqueue(ci_sync)
    synced, repository = await service.get_sync(ctx.actor, ci_sync.id)
    return schemas.SyncOut.of(synced, repository)


@router.get(
    "/architectures/{architecture}/git/syncs",
    response_model=schemas.SyncPageOut,
    response_model_by_alias=True,
    summary="Sync history of the bound repository (newest first)",
)
async def list_syncs(
    ctx: ArchitectureContext,
    service: GitServiceDep,
    cursor: str | None = Query(default=None, max_length=128),
    limit: int | None = Query(default=None, ge=1, le=100),
) -> schemas.SyncPageOut:
    page = await service.list_syncs(ctx.actor, _scope(ctx), cursor=cursor, limit=limit)
    repository = await service.binding(ctx.actor, _scope(ctx)) if page.data else None
    return schemas.SyncPageOut(
        data=[schemas.SyncOut.of(item, repository) for item in page.data if repository is not None],
        next_cursor=page.next_cursor,
    )


@router.get(
    "/orgs/{org}/git/syncs/{sync}",
    response_model=schemas.SyncOut,
    response_model_by_alias=True,
    summary="One sync: status, steps, plan, import, findings, cost",
)
async def get_sync(ctx: OrgContext, sync: str, service: GitServiceDep) -> schemas.SyncOut:
    ci_sync, repository = await service.get_sync(ctx, _sync_id(sync))
    return schemas.SyncOut.of(ci_sync, repository)


@router.post(
    "/architectures/{architecture}/proposals/{proposal}/pull-request",
    response_model=schemas.OpenPullRequestOut,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
    summary="Commit a proposal's Terraform on a branch and open a pull request (engineer+)",
)
async def open_proposal_pull_request(
    ctx: ArchitectureContext,
    proposal: str,
    service: GitServiceDep,
    body: schemas.OpenPullRequestIn | None = None,
) -> schemas.OpenPullRequestOut:
    pull = await service.open_proposal_pull_request(
        ctx.actor,
        _scope(ctx),
        proposal_id=_public_id(proposal, IdPrefix.PROPOSAL, "Proposal"),
        title=(body.title if body else None),
        rationale=(body.rationale if body else None),
    )
    return schemas.OpenPullRequestOut.of(pull)


@router.get(
    "/orgs/{org}/git/pull-requests",
    response_model=schemas.PullRequestListOut,
    response_model_by_alias=True,
    summary="Pull requests Octopoda opened or tracked in this org's repositories",
)
async def list_pull_requests(
    ctx: OrgContext,
    service: GitServiceDep,
    limit: int | None = Query(default=None, ge=1, le=100),
) -> schemas.PullRequestListOut:
    found = await service.list_pull_requests(ctx, limit=limit)
    return schemas.PullRequestListOut(
        data=[schemas.PullRequestOut.of(pull, repository) for pull, repository in found]
    )


@router.get(
    "/orgs/{org}/git/syncs/{sync}/comment",
    response_model=schemas.CommentOut,
    response_model_by_alias=True,
    summary="The PR-comment markdown for a finished sync (what the GitHub App posts)",
)
async def sync_comment(ctx: OrgContext, sync: str, service: GitServiceDep) -> schemas.CommentOut:
    return schemas.CommentOut(markdown=await service.comment(ctx, _sync_id(sync)))


@router.get(
    "/architectures/{architecture}/pr-comment",
    response_model=schemas.RangeCommentOut,
    response_model_by_alias=True,
    summary="PR comment between two versions: component/connection diff, findings delta, cost",
)
async def range_comment(
    ctx: ArchitectureContext,
    service: RangeCommentServiceDep,
    from_ref: Annotated[
        str, Query(alias="from", min_length=1, max_length=64, description="Older version: ver_…, 3 or v3")
    ],
    to_ref: Annotated[
        str, Query(alias="to", min_length=1, max_length=64, description="Newer version: ver_…, 5 or v5")
    ],
) -> schemas.RangeCommentOut:
    result = await service.render(
        ctx.actor,
        org_id=ctx.project.org_id,
        architecture_id=ctx.architecture.id,
        architecture=ctx.architecture.slug,
        from_ref=from_ref,
        to_ref=to_ref,
    )
    return schemas.RangeCommentOut(markdown=result.markdown, report=result.report)

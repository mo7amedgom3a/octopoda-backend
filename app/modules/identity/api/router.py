"""FastAPI APIRouter for the identity module (mounted under the API version prefix)."""

from uuid import UUID

from fastapi import APIRouter, Response, status

from app.api.deps import IdentityServiceDep, OrgContext, PrincipalDep
from app.core.errors import NotFoundError, OctopodaError
from app.core.ids import IdPrefix, decode, encode
from app.modules.identity.api.schemas import (
    ActorOut,
    CreateOrgIn,
    CreateTokenIn,
    DevTokenIn,
    DevTokenOut,
    MembershipOut,
    MeOut,
    OrganizationOut,
    OrgOut,
    TokenCreatedOut,
    TokenOut,
    TokenPageOut,
)
from app.modules.identity.application.dto import IssuedToken
from app.modules.identity.domain.entities import ApiToken, Organization
from app.modules.identity.domain.value_objects import Role
from app.shared.authz import scopes_for_role
from app.shared.vocabulary import ActorRef

router = APIRouter(tags=["identity"])

ERROR_TOKEN_NOT_FOUND = "OCTO_ID_404_TOKEN_NOT_FOUND"  # noqa: S105 - error code, not a secret
ERROR_ORG_NOT_FOUND = "OCTO_ID_404_ORG_NOT_FOUND"


@router.post(
    "/auth/dev-token",
    response_model=DevTokenOut,
    response_model_by_alias=True,
    summary="Sign in locally and bootstrap the dev org (disabled outside local/test)",
)
async def dev_token(
    service: IdentityServiceDep,
    body: DevTokenIn | None = None,
) -> DevTokenOut:
    payload = body or DevTokenIn()
    issued = await service.issue_dev_token(email=payload.email, name=payload.name, org_slug=payload.org_slug)
    return DevTokenOut(
        access_token=issued.access_token,
        expires_at=issued.expires_at,
        actor=_actor_out(issued.actor),
        organization=_org_out(issued.organization),
        role=issued.role,
        scopes=sorted(issued.scopes),
    )


@router.get("/me", response_model=MeOut, response_model_by_alias=True, summary="Current principal")
async def me(principal: PrincipalDep, service: IdentityServiceDep) -> MeOut:
    if principal.user_id is not None:
        memberships = await service.memberships_for(principal.user_id)
        scopes = sorted({scope for view in memberships for scope in scopes_for_role(view.role)})
        return MeOut(
            actor=_actor_out(principal.actor),
            memberships=[_membership_out(view.organization, view.role) for view in memberships],
            scopes=scopes,
        )
    organization = (
        await service.get_organization(principal.token_org_id) if principal.token_org_id is not None else None
    )
    token_memberships = [_membership_out(organization, None)] if organization is not None else []
    return MeOut(
        actor=_actor_out(principal.actor),
        memberships=token_memberships,
        scopes=sorted(principal.scopes),
    )


@router.post(
    "/orgs",
    response_model=OrgOut,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
    summary="Create an organization (the caller becomes its owner)",
)
async def create_org(body: CreateOrgIn, principal: PrincipalDep, service: IdentityServiceDep) -> OrgOut:
    organization, membership = await service.create_org(principal, name=body.name, slug=body.slug)
    return OrgOut(organization=_org_out(organization), role=membership.role)


@router.get(
    "/orgs/{org}", response_model=OrgOut, response_model_by_alias=True, summary="Read one organization"
)
async def get_org(ctx: OrgContext, service: IdentityServiceDep) -> OrgOut:
    organization = await service.get_organization(ctx.org_id)
    if organization is None:
        raise NotFoundError("Organization not found", code=ERROR_ORG_NOT_FOUND)
    return OrgOut(organization=_org_out(organization), role=ctx.role)


@router.get(
    "/orgs/{org}/tokens",
    response_model=TokenPageOut,
    response_model_by_alias=True,
    summary="List API tokens (admins see the org; everyone else sees their own)",
)
async def list_tokens(ctx: OrgContext, service: IdentityServiceDep) -> TokenPageOut:
    tokens = await service.list_tokens(ctx)
    return TokenPageOut(data=[_token_out(token) for token in tokens])


@router.post(
    "/orgs/{org}/tokens",
    response_model=TokenCreatedOut,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
    summary="Create an API token (engineers: their own MCP token); the secret is returned once",
)
async def create_token(body: CreateTokenIn, ctx: OrgContext, service: IdentityServiceDep) -> TokenCreatedOut:
    project_ids = [_public_id(value, IdPrefix.PROJECT) for value in body.project_ids or []]
    issued: IssuedToken = await service.create_token(
        ctx,
        name=body.name,
        kind=body.kind,
        scopes=tuple(body.scopes) if body.scopes else None,
        project_ids=project_ids or None,
        expires_at=body.expires_at,
        disabled_tools=body.disabled_tools,
    )
    created = _token_out(issued.token)
    return TokenCreatedOut(**created.model_dump(), secret=issued.secret)


@router.delete(
    "/orgs/{org}/tokens/{token_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Revoke an API token (admin or the token's creator; idempotent)",
)
async def revoke_token(token_id: str, ctx: OrgContext, service: IdentityServiceDep) -> Response:
    await service.revoke_token(ctx, _public_id(token_id, IdPrefix.TOKEN))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- mappers ---------------------------------------------------------------------------------


def _org_out(organization: Organization) -> OrganizationOut:
    return OrganizationOut(
        id=encode(IdPrefix.ORGANIZATION, organization.id),
        slug=organization.slug,
        name=organization.name,
        plan=organization.plan,
        home_region=organization.home_region,
    )


def _actor_out(actor: ActorRef) -> ActorOut:
    return ActorOut(type=str(actor.type), id=str(actor.id), name=actor.name)


def _membership_out(organization: Organization, role: Role | None) -> MembershipOut:
    return MembershipOut(organization=_org_out(organization), role=role)


def _token_out(token: ApiToken) -> TokenOut:
    return TokenOut(
        id=encode(IdPrefix.TOKEN, token.id),
        name=token.name,
        kind=token.kind,
        token_prefix=token.token_prefix,
        scopes=list(token.scopes),
        project_ids=[encode(IdPrefix.PROJECT, project_id) for project_id in token.project_ids or []] or None,
        disabled_tools=sorted(token.tool_permissions.disabled_tools),
        created_at=token.created_at,
        created_by=encode(IdPrefix.USER, token.created_by) if token.created_by is not None else None,
        expires_at=token.expires_at,
        revoked_at=token.revoked_at,
        last_used_at=token.last_used_at,
    )


def _public_id(value: str, prefix: IdPrefix) -> UUID:
    try:
        return decode(value, prefix)
    except ValueError as exc:
        raise OctopodaError(
            f"Invalid {prefix.value} id",
            code="OCTO_VALIDATION_FAILED",
            status_code=422,
        ) from exc

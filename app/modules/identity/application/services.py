"""Identity use cases: dev bootstrap, authentication, tenant resolution, orgs and API tokens.

One public method per use case. No ``commit`` here: the API layer owns the transaction boundary
(``app.core.db.unit_of_work.get_write_session``), so every use case composes and a failed request
leaves nothing behind.

Security rules encoded in this file:

- every credential failure is a 401 with the same envelope (never leak which part failed);
- an organization the actor cannot see is a **404**, never a 403 (no tenant enumeration);
- the JWT never carries the organization — it comes from the path and is checked against membership;
- a token's scopes can never exceed the role of the person who created it.
"""

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import ConflictError, ForbiddenError, NotFoundError, UnauthorizedError
from app.core.ids import IdPrefix, decode, encode
from app.core.security import (
    InvalidTokenError,
    create_access_token,
    decode_access_token,
    hash_token_secret,
    new_api_token,
    parse_api_token,
    verify_token_secret,
)
from app.modules.identity.application.dto import DevToken, IssuedToken, MembershipView
from app.modules.identity.application.policy import (
    DEFAULT_TOKEN_SCOPES,
    ensure_scopes_within,
    require_role,
)
from app.modules.identity.domain.entities import ApiToken, Membership, Organization, User
from app.modules.identity.domain.repositories import (
    MembershipRepository,
    OrganizationRepository,
    TokenRepository,
    UserRepository,
)
from app.modules.identity.domain.value_objects import (
    Plan,
    Role,
    Scope,
    TokenKind,
    ToolPermissions,
)
from app.shared.audit import AuditAction, AuditEntry, AuditTrail, NullAuditTrail
from app.shared.authz import ActorContext, Principal, role_at_least, scopes_for_role
from app.shared.clock import utcnow
from app.shared.slug import slugify as _slugify
from app.shared.vocabulary import ActorRef, ActorType

DEFAULT_REGION = "me-central-1"
DEV_ENVIRONMENTS = frozenset({"local", "test"})
DEV_SUBJECT_PREFIX = "dev:"
LAST_USED_INTERVAL = timedelta(seconds=60)
ORG_ID_PREFIX = IdPrefix.ORGANIZATION.value
#: Kinds an engineer may mint for themselves (admin-only kinds: ci).
SELF_SERVE_TOKEN_KINDS: frozenset[TokenKind] = frozenset({TokenKind.MCP, TokenKind.PERSONAL})

ERROR_ORG_NOT_FOUND = "OCTO_ID_404_ORG_NOT_FOUND"
ERROR_DEV_DISABLED = "OCTO_ID_404_DEV_AUTH_DISABLED"
ERROR_SLUG_TAKEN = "OCTO_ID_409_SLUG_TAKEN"
ERROR_ORG_CREATE_DENIED = "OCTO_ID_403_ORG_CREATE_DENIED"
ERROR_TOKEN_KIND = "OCTO_ID_403_TOKEN_KIND"  # noqa: S105 - an error code, not a secret
ERROR_TOKEN_NOT_FOUND = "OCTO_ID_404_TOKEN_NOT_FOUND"  # noqa: S105 - an error code, not a secret

_TOKEN_ACTOR_TYPES: dict[TokenKind, ActorType] = {
    TokenKind.CI: ActorType.CI,
    TokenKind.MCP: ActorType.AGENT,
    TokenKind.PERSONAL: ActorType.USER,
}


def slugify(name: str) -> str:
    """Deterministic org slug: the shared rule, falling back to ``org`` when nothing survives."""
    return _slugify(name) or "org"


class IdentityService:
    """Repositories are injected by the composition root (``app/api/deps.py``).

    The application layer must not import infrastructure (enforced by ``lint-imports``); it only
    depends on the repository Protocols and on the SQLAlchemy session for savepoints.
    """

    def __init__(
        self,
        session: AsyncSession,
        settings: Settings,
        *,
        orgs: OrganizationRepository,
        users: UserRepository,
        memberships: MembershipRepository,
        tokens: TokenRepository,
        audit: AuditTrail | None = None,
    ) -> None:
        self._session = session
        self._settings = settings
        self._orgs = orgs
        self._users = users
        self._memberships = memberships
        self._tokens = tokens
        self._audit = audit or NullAuditTrail()

    # --- development bootstrap ---------------------------------------------------------------

    async def bootstrap_dev(
        self,
        *,
        email: str,
        name: str | None = None,
        org_slug: str = "acme",
    ) -> tuple[Organization, User, Membership]:
        """Get-or-create the dev org, user and owner membership (idempotent, race-safe)."""
        _require_dev(self._settings)
        org = await self._get_or_create_org(org_slug)
        user = await self._get_or_create_user(email, name)
        membership = await self._get_or_create_membership(org, user, Role.OWNER)
        return org, user, membership

    async def issue_dev_token(
        self,
        *,
        email: str,
        name: str | None = None,
        org_slug: str = "acme",
    ) -> DevToken:
        org, user, membership = await self.bootstrap_dev(email=email, name=name, org_slug=org_slug)
        subject = encode(IdPrefix.USER, user.id)
        token, expires_at = create_access_token(
            subject,
            issuer=self._settings.auth_jwt_issuer,
            audience=self._settings.auth_jwt_audience,
            secret=self._settings.jwt_secret(),
            ttl_minutes=self._settings.auth_jwt_ttl_minutes,
            email=user.email,
        )
        actor = ActorRef(type=ActorType.USER, id=subject, name=user.name)
        return DevToken(
            access_token=token,
            expires_at=expires_at,
            actor=actor,
            organization=org,
            role=membership.role,
            scopes=scopes_for_role(membership.role),
        )

    async def _get_or_create_org(self, slug: str) -> Organization:
        normalized = slug.strip().lower()
        if existing := await self._orgs.get_by_slug(normalized):
            return existing
        organization = Organization(
            slug=normalized,
            name=normalized.replace("-", " ").title(),
            plan=Plan.FREE,
            home_region=DEFAULT_REGION,
        )
        try:
            async with self._session.begin_nested():
                return await self._orgs.create(organization)
        except IntegrityError:
            existing = await self._orgs.get_by_slug(normalized)
            if existing is None:
                raise
            return existing

    async def _get_or_create_user(self, email: str, name: str | None) -> User:
        normalized = email.strip().lower()
        subject = f"{DEV_SUBJECT_PREFIX}{normalized}"
        if existing := await self._users.get_by_external_subject(subject):
            return existing
        if existing := await self._users.get_by_email(normalized):
            return existing
        user = User(external_subject=subject, email=normalized, name=name or normalized.split("@")[0])
        try:
            async with self._session.begin_nested():
                return await self._users.create(user)
        except IntegrityError:
            existing = await self._users.get_by_email(normalized)
            if existing is None:
                raise
            return existing

    async def _get_or_create_membership(
        self, organization: Organization, user: User, role: Role
    ) -> Membership:
        if existing := await self._memberships.get(organization.id, user.id):
            return existing
        membership = Membership(org_id=organization.id, user_id=user.id, role=role)
        try:
            async with self._session.begin_nested():
                return await self._memberships.create(membership)
        except IntegrityError:
            existing = await self._memberships.get(organization.id, user.id)
            if existing is None:
                raise
            return existing

    # --- authentication ----------------------------------------------------------------------

    async def authenticate(self, credential: str) -> Principal:
        """Resolve a bearer credential to a principal (no tenant yet). Raises 401 on any failure."""
        if not credential:
            raise UnauthorizedError()
        if parts := parse_api_token(credential):
            return await self._authenticate_token(*parts)
        return await self._authenticate_access_token(credential)

    async def _authenticate_token(self, prefix: str, secret: str) -> Principal:
        token = await self._tokens.get_by_prefix(prefix)
        if token is None or not verify_token_secret(token.secret_hash, secret):
            raise UnauthorizedError("Invalid API token")
        now = utcnow()
        if token.revoked_at is not None:
            raise UnauthorizedError("API token has been revoked")
        if token.expires_at is not None and token.expires_at <= now:
            raise UnauthorizedError("API token has expired")
        if token.last_used_at is None or now - token.last_used_at >= LAST_USED_INTERVAL:
            await self._tokens.touch_last_used(token.id, now)
        kind = TokenKind(token.kind)
        actor = ActorRef(
            type=_TOKEN_ACTOR_TYPES.get(kind, ActorType.CI),
            id=encode(IdPrefix.TOKEN, token.id),
            name=token.name,
            token_id=token.id,
        )
        return Principal(
            actor=actor,
            scopes=frozenset(token.scopes),
            token_id=token.id,
            token_org_id=token.org_id,
            project_ids=token.project_ids,
            disabled_tools=frozenset(token.tool_permissions.disabled_tools),
        )

    async def _authenticate_access_token(self, credential: str) -> Principal:
        try:
            claims = decode_access_token(
                credential,
                issuer=self._settings.auth_jwt_issuer,
                audience=self._settings.auth_jwt_audience,
                secret=self._settings.jwt_secret(),
            )
        except InvalidTokenError as exc:
            raise UnauthorizedError("Invalid or expired access token") from exc
        subject = str(claims.get("sub") or "")
        try:
            user_id = decode(subject, IdPrefix.USER)
        except ValueError as exc:
            raise UnauthorizedError("Invalid access token subject") from exc
        user = await self._users.get_by_id(user_id)
        if user is None:
            raise UnauthorizedError("Unknown user")
        actor = ActorRef(type=ActorType.USER, id=subject, name=user.name)
        return Principal(actor=actor, scopes=frozenset(), user_id=user.id)

    # --- tenant resolution -------------------------------------------------------------------

    async def resolve_actor(self, principal: Principal, org_ref: str) -> ActorContext:
        """Resolve the organization from the path and check the actor may see it."""
        organization = await self._resolve_org(org_ref)
        if organization is None:
            raise NotFoundError("Organization not found", code=ERROR_ORG_NOT_FOUND)
        if principal.token_org_id is not None and principal.token_org_id != organization.id:
            raise NotFoundError("Organization not found", code=ERROR_ORG_NOT_FOUND)
        if principal.user_id is None:
            return ActorContext(
                actor=principal.actor,
                org_id=organization.id,
                org_slug=organization.slug,
                role=None,
                scopes=principal.scopes,
                project_ids=principal.project_ids,
                token_id=principal.token_id,
            )
        membership = await self._memberships.get(organization.id, principal.user_id)
        if membership is None:
            raise NotFoundError("Organization not found", code=ERROR_ORG_NOT_FOUND)
        return ActorContext(
            actor=principal.actor,
            org_id=organization.id,
            org_slug=organization.slug,
            role=membership.role,
            scopes=scopes_for_role(membership.role),
            token_id=principal.token_id,
        )

    async def _resolve_org(self, org_ref: str) -> Organization | None:
        reference = org_ref.strip()
        if reference.startswith(f"{ORG_ID_PREFIX}_"):
            try:
                org_id = decode(reference, IdPrefix.ORGANIZATION)
            except ValueError:
                return None
            return await self._orgs.get_by_id(org_id)
        return await self._orgs.get_by_slug(reference.lower())

    async def get_organization(self, org_id: UUID) -> Organization | None:
        return await self._orgs.get_by_id(org_id)

    async def get_membership_role(self, org_id: UUID, user_id: UUID) -> Role | None:
        membership = await self._memberships.get(org_id, user_id)
        return membership.role if membership is not None else None

    # --- organizations -----------------------------------------------------------------------

    async def create_org(
        self, principal: Principal, *, name: str, slug: str | None = None
    ) -> tuple[Organization, Membership]:
        if principal.user_id is None:
            raise ForbiddenError("API tokens cannot create organizations", code=ERROR_ORG_CREATE_DENIED)
        candidate = (slug or slugify(name)).strip().lower()
        if candidate.startswith(f"{ORG_ID_PREFIX}_"):
            raise ConflictError(f"Slug {candidate!r} uses the reserved id prefix", code=ERROR_SLUG_TAKEN)
        if await self._orgs.get_by_slug(candidate):
            raise ConflictError(f"Slug {candidate!r} is taken", code=ERROR_SLUG_TAKEN)
        organization = Organization(
            slug=candidate, name=name.strip(), plan=Plan.FREE, home_region=DEFAULT_REGION
        )
        try:
            async with self._session.begin_nested():
                await self._orgs.create(organization)
        except IntegrityError as exc:
            raise ConflictError(f"Slug {candidate!r} is taken", code=ERROR_SLUG_TAKEN) from exc
        membership = await self._memberships.create(
            Membership(org_id=organization.id, user_id=principal.user_id, role=Role.OWNER)
        )
        return organization, membership

    async def memberships_for(self, user_id: UUID) -> list[MembershipView]:
        views: list[MembershipView] = []
        for membership in await self._memberships.list_for_user(user_id):
            organization = await self._orgs.get_by_id(membership.org_id)
            if organization is not None:
                views.append(MembershipView(organization=organization, role=membership.role))
        return views

    # --- API tokens --------------------------------------------------------------------------

    async def create_token(
        self,
        actor: ActorContext,
        *,
        name: str,
        kind: TokenKind,
        scopes: tuple[Scope, ...] | None = None,
        project_ids: list[UUID] | None = None,
        expires_at: datetime | None = None,
        disabled_tools: list[str] | None = None,
    ) -> IssuedToken:
        """Mint a token. Admins may mint any kind; engineers mint their own MCP/personal tokens.

        Self-serve exists so a person can connect their own agent without an admin; the scopes are
        still capped by the creator's role, and a token can never carry more than its creator.
        """
        require_role(actor, Role.ENGINEER)
        created_by = _actor_user_id(actor)
        if not role_at_least(actor.role, Role.ADMIN) and (
            kind not in SELF_SERVE_TOKEN_KINDS or created_by is None
        ):
            raise ForbiddenError(
                "Engineers can create personal MCP tokens only",
                code=ERROR_TOKEN_KIND,
            )
        requested = scopes if scopes else DEFAULT_TOKEN_SCOPES[kind]
        ensure_scopes_within(actor, requested)
        parts = new_api_token()
        token = ApiToken(
            org_id=actor.org_id,
            name=name.strip(),
            kind=kind,
            token_prefix=parts.prefix,
            secret_hash=hash_token_secret(parts.secret),
            scopes=[scope.value for scope in requested],
            project_ids=project_ids,
            tool_permissions=ToolPermissions(disabled_tools=sorted(set(disabled_tools or []))),
            created_by=created_by,
            expires_at=expires_at,
        )
        await self._tokens.create(token)
        await self._audit.record(
            AuditEntry(
                org_id=actor.org_id,
                actor=actor.actor,
                action=AuditAction.TOKEN_CREATED,
                subject_type="token",
                subject_id=encode(IdPrefix.TOKEN, token.id),
                detail={
                    "name": token.name,
                    "kind": token.kind.value,
                    "scopes": list(token.scopes),
                    "projectIds": [encode(IdPrefix.PROJECT, pid) for pid in project_ids or []],
                    "prefix": token.token_prefix,
                },
            )
        )
        return IssuedToken(token=token, secret=parts.token)

    async def list_tokens(self, actor: ActorContext) -> list[ApiToken]:
        """Admins see the org's tokens; everybody else sees only the tokens they created."""
        if role_at_least(actor.role, Role.ADMIN):
            return await self._tokens.list_for_org(actor.org_id)
        creator = _actor_user_id(actor)
        if creator is None:
            return []
        return await self._tokens.list_for_org(actor.org_id, creator_id=creator)

    async def revoke_token(self, actor: ActorContext, token_id: UUID) -> None:
        """Admins revoke anything; a creator revokes their own; anyone else gets a 404."""
        token = await self._tokens.get_for_org(actor.org_id, token_id)
        if token is None:
            return  # unknown or cross-tenant: nothing happened, nothing to audit
        if not role_at_least(actor.role, Role.ADMIN) and token.created_by != _actor_user_id(actor):
            raise NotFoundError("Token not found", code=ERROR_TOKEN_NOT_FOUND)
        if not await self._tokens.revoke(actor.org_id, token_id, utcnow()):
            return  # already revoked
        await self._audit.record(
            AuditEntry(
                org_id=actor.org_id,
                actor=actor.actor,
                action=AuditAction.TOKEN_REVOKED,
                subject_type="token",
                subject_id=encode(IdPrefix.TOKEN, token_id),
            )
        )


def _require_dev(settings: Settings) -> None:
    if settings.environment not in DEV_ENVIRONMENTS:
        raise NotFoundError("Development sign-in is disabled", code=ERROR_DEV_DISABLED)


def _actor_user_id(actor: ActorContext) -> UUID | None:
    if actor.role is None:
        return None
    try:
        return decode(actor.actor.id, IdPrefix.USER)
    except ValueError:
        return None

# `identity` module

> **Status: dev auth implemented (28 Nov 2026).** Bearer authentication (dev HS256 JWT + `oct_…`
> API tokens with argon2id hashes), `GET /v1/me`, `POST /v1/orgs`, `GET /v1/orgs/{org}` and the full
> token lifecycle (create/list/revoke) are live, with role/scope guards and tenant 404s. Invitations,
> member management, Cognito and audit hooks are still open (see *Not implemented yet* below).

> **Data layer: implemented (27 Nov 2026).** Domain entities, value objects (enums + JSONB
> documents), ORM rows and mappers exist; see [Data ownership](#data-ownership). Repositories,
> services and routes are still stubs.

Owns **who the user is, which organization they belong to, and what they may do**: users,
organizations, memberships, roles and machine tokens. It is the tenancy root of the product;
every other module scopes its queries by the actor and org resolved here.

## Why it exists

The warehouse is multi-tenant and shared by people, CI jobs and external agents. Every request
must answer three questions before any business logic runs:

1. **Who** is calling? (person, CI token, MCP client)
2. **Which org/project** may they touch? (tenant scope, not just a token claim)
3. **What** are they allowed to do? (role + scopes, server-side)

If this module is wrong, every other module leaks data. Cross-tenant access must return **404**
(not 403) to avoid enumeration.

Product references: [WH-1 / CO-3](../../../../docs/product_context/06-prd-v3.md), [AG-3](../../../../docs/product_context/06-prd-v3.md),
[API: tenancy types](../../../../docs/product_context/api-data-structure.md).

## Responsibilities

- Provision a local user from the identity provider (Cognito `sub` in the target design; a local
  dev adapter is allowed behind the same port).
- Create organizations; the creator becomes `owner`.
- Invite/accept members (P1) and manage membership lifecycle.
- Enforce roles: `owner`, `admin`, `engineer`, `viewer`.
- Issue, list and revoke API tokens for machines: `ci`, `mcp`, `personal`.
- Hash tokens at rest; show the secret **once**; support expiry, last-used and revocation.
- Enforce token scopes and project limits.
- Resolve an `ActorContext` for every API request (org memberships, role, scopes).
- Emit audit events for sign-in, membership, role and token changes.

## Boundaries (what it does not do)

- **Does not own projects, architectures, graph, versions, layout or evidence.** It only
  resolves the actor and org scope; the owning module enforces its own resource rules.
- **Does not own billing** (plan entitlements/ledger later); it may expose the org plan label
  but does not mutate credit balances.
- **Does not store cloud credentials.** There is no field or endpoint for AWS/GCP/Azure keys.
- **Does not implement GitHub login or Git webhook auth.** GitHub App installation/tokens belong
  to `git_integration`; identity only links the external subject to a user.
- **Does not make authorization decisions for domain-specific actions**; it supplies roles and
  scopes, and the owning module (e.g. warehouse) checks the action-specific permission through
  its application service.
- **Does not send invitations/emails** in the MVP; a manual invite/list flow is acceptable.

## Domain model (planned)

| Type | Meaning | Key rules |
| --- | --- | --- |
| `Organization` | Tenant/billing boundary | ID `org_…`; unique slug/name per environment; archive is soft |
| `User` | A person | ID `usr_…`; one identity-provider subject per user; email verified by IdP |
| `Membership` | User ↔ org ↔ role | Unique `(org_id, user_id)`; at least one `owner` per org |
| `Role` | `owner`, `admin`, `engineer`, `viewer` | Server-side hierarchy; last owner cannot be removed/demoted |
| `ApiToken` | Machine credential | ID `tok_…`; secret `oct_…` shown once, stored as a strong hash; scopes + optional `projectIds`; expiry/revocation |
| `TokenKind` | `ci`, `mcp`, `personal` | Affects default scopes and UI copy only; always enforce scopes |
| `Scope` | Capability string | `arch:read`, `arch:write`, `runs:write`, `proofs:request`, `proofs:approve` (people only), `billing:read`, `admin` |
| `ActorContext` | Resolved caller | `{type: user|agent|ci, id, org_id, role, scopes, project_ids}`; immutable |
| `Invitation` (P1) | Pending membership | Token hashed, expiry, single use, email-bound |

### Role matrix (proposed, confirm before implementation)

| Action | viewer | engineer | admin | owner |
| --- | :---: | :---: | :---: | :---: |
| Read architecture/evidence | ✓ | ✓ | ✓ | ✓ |
| Submit change set (non-destructive) | — | ✓ | ✓ | ✓ |
| Import / start runs | — | ✓ | ✓ | ✓ |
| Approve destructive change set | — | — | ✓ | ✓ |
| Create/revoke API tokens | — | — | ✓ | ✓ |
| Manage members/roles | — | — | ✓ | ✓ |
| Billing / delete org | — | — | — | ✓ |

The final matrix must be tested per role/action pair. When in doubt, deny.

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec` composition root | wired |
| `api/router.py` | Empty `APIRouter(tags=["identity"])` mounted at `/v1` | empty |
| `api/dependencies.py` | Auth/role/scope dependencies | stub |
| `api/schemas.py` | Pydantic contracts | stub |
| `application/services.py` | Use cases | stub |
| `application/commands.py`, `queries.py`, `dto.py` | Intents, reads, outputs | stub |
| `domain/entities.py`, `value_objects.py` | Org/user/membership/token model | implemented |
| `domain/exceptions.py` | Stable `OCTO_IDENTITY_*` codes | stub |
| `domain/events.py` | Membership/token events | stub |
| `domain/repositories.py` | Repository Protocols | stub |
| `ports/inbound.py` | Public facade used by other modules/API | stub |
| `ports/outbound.py` | Audit/identity-provider ports | stub |
| `infrastructure/models.py`, `mappers.py`, `repositories.py` | Persistence | models + mappers implemented; repositories stub |
| `adapters/` | External identity-provider adapter | empty |

## Public contract (target)

`ports/inbound.py` should expose a narrow facade, not the ORM:

```python
class IdentityFacade(Protocol):
    async def resolve_actor(self, credential: str) -> ActorContext: ...
    async def get_membership(self, org_id: str, user_id: str) -> MembershipDTO: ...
    async def require_role(self, actor: ActorContext, org_id: str, minimum: Role) -> None: ...
    async def principal_for_token(self, token: str) -> ActorContext: ...
```

Outbound ports:

- `AuditPort` — append auth/membership/token events.
- `IdentityProviderPort` — verify JWT claims / fetch user info (Cognito adapter, local dev
  adapter).
- `ClockPort` / `IdPort` only if the domain needs deterministic tests; otherwise use core
  utilities from infrastructure.

## Use cases and business rules

1. **Authenticate a person** — verify JWT signature/issuer/audience/expiry; map `sub` to a
   local `User`; create on first login; load memberships. Never trust `org_id` from the token
   alone.
2. **Create organization** — authenticated user; create org + owner membership atomically;
   emit `org.created`; reject duplicate slug.
3. **Invite member** (P1) — admin/owner; role cannot exceed inviter's authority; single-use
   token with expiry; re-invite invalidates the previous token.
4. **Change role** — admin/owner; cannot demote the last owner; cannot grant `owner` unless
   owner; role changes are audited.
5. **Remove member** — admin/owner; removing the last owner is forbidden; revoke their tokens?
   (No — personal tokens belong to the user and may span orgs; project tokens must be revoked
   separately.)
6. **Create token** — admin/owner or self for personal; choose kind/scopes/project limits;
   generate `oct_…` with high entropy; store only a hash; return the secret once; audit.
7. **Revoke token** — immediate; idempotent; 204; audit.
8. **Authenticate a machine** — look up token hash, check expiry/revocation/scopes; update
   `last_used_at` at most once per interval; return `ActorContext`.
9. **Authorize an action** — role + scope + tenant membership; deny by default; cross-tenant =
   404. Return a stable error code.
10. **List members/tokens** — scoped to org; never return token secrets or hashes.

## API

Implemented: `POST /v1/auth/dev-token` (local/test only), `GET /v1/me`, `POST /v1/orgs`,
`GET /v1/orgs/{org}` (public id or slug), `GET|POST /v1/orgs/{org}/tokens`,
`DELETE /v1/orgs/{org}/tokens/{tokenId}`. Still planned:

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/v1/me` | Current user + memberships |
| `POST` | `/v1/orgs` | Create org |
| `GET`, `PATCH` | `/v1/orgs/{orgId}` | Read/update org |
| `GET`, `POST` | `/v1/orgs/{orgId}/members` | List/invite members |
| `PATCH`, `DELETE` | `/v1/orgs/{orgId}/members/{userId}` | Change role/remove |
| `GET`, `POST` | `/v1/orgs/{orgId}/tokens` | List/create API tokens |
| `DELETE` | `/v1/orgs/{orgId}/tokens/{tokenId}` | Revoke token |
| `POST` | `/v1/ws/ticket` | Short-lived WebSocket ticket (if not in realtime core) |

Contract details: [API/data structures §REST](../../../../docs/product_context/api-data-structure.md).

## Events and workflows

| Event | When | Consumers |
| --- | --- | --- |
| `org.created` | Org + owner membership created | audit, notifications |
| `member.changed` | Invite/role/removal | audit, UI |
| `token.created` / `token.revoked` | Machine credential lifecycle | audit |

No Temporal workflows are needed for MVP identity. Invitation emails (later) would be an
activity, not a workflow.

## Data ownership

Implemented in Postgres schema **`identity`** (migration `0002_initial_schema`). The database
stores data only: PKs and indexes, no FKs/CHECKs/triggers/defaults. This module's services
enforce every rule. Design: [data model](../../../docs/data-model.md); columns:
[table reference](../../../docs/data-model-reference.md#identity).

| Table | Entity (`domain/entities.py`) | Row (`infrastructure/models.py`) | Unique indexes |
| --- | --- | --- | --- |
| `identity.api_tokens` | `ApiToken` | `ApiTokenRow` (PK `id`) | `(token_prefix)` |
| `identity.entitlements` | `Entitlement` | `EntitlementRow` (PK `org_id`) | — |
| `identity.invitations` | `Invitation` | `InvitationRow` (PK `id`) | `(token_hash)` |
| `identity.memberships` | `Membership` | `MembershipRow` (PK `id`) | `(org_id, user_id)` |
| `identity.organizations` | `Organization` | `OrganizationRow` (PK `id`) | `(slug)` |
| `identity.users` | `User` | `UserRow` (PK `id`) | `(email)`; `(external_subject)` |

## Dependencies and collaboration

- **Consumes:** none (only core infrastructure and audit).
- **Exposed to:** every API-facing module via `IdentityFacade` / resolved `ActorContext`; the
  API dependency layer calls it. Other modules must not query identity tables.
- **Cross-module rule:** identity never imports another business module. Audit is called through
  an outbound port/adapter or via events.
- **Tenant resolution:** the org is taken from the path and verified against membership. A
  project/architecture scope is resolved by the owning module (`projects`, `warehouse`) and
  must also be validated against the same org.

## Invariants and security

- No cloud credentials, ever.
- Token secrets are shown once and stored hashed (Argon2id/bcrypt or HMAC-SHA-256 with a
  server key). Never log them.
- JWT verification: signature, issuer, audience, expiry, not-before; clock skew bounded.
- Server-side RBAC; the UI hiding a button is not authorization.
- Cross-tenant reads/writes return 404; automated tests attempt them for every role.
- The last owner of an org cannot be removed or demoted.
- Revocation is immediate; tokens are checked on every request (cache with short TTL at most).
- Audit every auth/membership/token mutation, with actor, target and outcome.
- Rate-limit token creation and authentication failures.

## Testing focus

- Role/action matrix (every role × protected action).
- Cross-tenant membership/token access → 404.
- Token: entropy, hashing, one-time display, expiry, revocation, scope enforcement, last-used
  update throttling.
- JWT: valid/expired/wrong audience/wrong issuer/missing claim.
- Invitation: expiry, single use, re-invite invalidation (P1).
- Last-owner protection.
- Audit event emitted exactly once for each mutation (idempotent retry).
- API schemas never return hashes/secrets.

## Open questions / next steps

1. **Auth provider:** Cognito (product target) vs a local dev JWT. Keep it behind
   `IdentityProviderPort`; decide in ADR D7.
2. **Role matrix:** confirm with product; especially who may approve destructive change sets and
   proofs.
3. **Token format:** `oct_…` prefix + random secret; define hashing algorithm and rotation.
4. **Invitations:** email delivery is out of scope for MVP; manual member add may be enough.
5. **Billing ownership:** plan/credits currently appear in the API surface but no module owns
   them; decide whether identity only reads plan or a billing module is added later.
6. **WebSocket ticket:** decide whether it belongs here or in `core/realtime`.

## Not implemented yet

| Item | Why it waits |
| --- | --- |
| Invitations, member list/invite, role changes, last-owner protection | P1; no workspace UI needs them yet |
| Cognito / real identity-provider adapter behind `IdentityProviderPort` | ADR D7, post-MVP |
| Audit events for sign-in, org, membership and token mutations | ships with `audit` (M-AUD-01) |
| Rate limiting on authentication failures and token creation (`429`) | token entropy (256-bit secret) makes brute force impractical for the MVP |
| Redis cache of token verification | revocation must stay immediate; revisit at the performance gate |
| `POST /v1/ws/ticket` | M-RT-01 |
| Project-scoped token *enforcement* | the owning modules read `project_ids` from `ActorContext` |

## Related

- [Modules index](../README.md) · [Shared kernel](../../core/README.md) · [Backend overview](../../../README.md)
- [Architecture](../../../docs/architecture.md) · [API contract](../../../../docs/product_context/api-data-structure.md)
- [PRD WH-1/CO-3](../../../../docs/product_context/06-prd-v3.md)

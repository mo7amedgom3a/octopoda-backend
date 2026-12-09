# `mcp` module

> **Status (4 Dec 2026): live, token-first.** `POST /v1/mcp` serves MCP over Streamable HTTP
> (JSON-RPC 2.0, stateless) in **two protocol eras**: the modern `2026-07-28` revision
> (`server/discover`, per-request `_meta`, `MCP-Protocol-Version`/`Mcp-Method`/`Mcp-Name`, typed
> results) and legacy `initialize` handshakes down to `2024-11-05`. Tools come from the agents tool
> layer through `agents.ports.inbound.AgentToolsPort`, so there is one allowlist and no apply tool;
> `list_architectures` is answered here because it is not scoped to one architecture. Each tool
> needs one scope (`domain/value_objects.TOOL_SCOPES`); every architecture tool also needs an
> `architectureId`. Calls are audited (`mcp.tool_call`), recorded in `agents.tool_calls`,
> rate-limited per caller (Redis-shared, in-process fallback) and can be switched off server-wide
> (`MCP_DISABLED_TOOLS`) or per token (`disabledTools`). `propose_changes` retries replay the first
> proposal for an hour (`core.idempotency_keys`). `GET /v1/mcp/tools` is the manifest and
> `GET /v1/mcp/setup` is the client setup catalog (absolute endpoint + copyable recipes). Auth is a bearer `oct_…` token — org-wide (admin) or self-serve personal (engineer);
> OAuth is **not built yet** (see [docs/mcp/oauth.md](../../../../docs/mcp/oauth.md)). Client guides:
> [docs/mcp/](../../../../docs/mcp/README.md). Handoff:
> [adel-agents-handoff.md](../../../../docs/backlog/adel-agents-handoff.md).

Owns the **MCP server** that exposes the warehouse to external agents (Claude Code, Cursor,
CLI/IDE agents). Tools are read/query/propose/validate only. **There is no apply tool and no
cloud access.**

## Why it exists

Agents are a first-class authoring surface, but they must not become a second writer. MCP gives
external agents a typed, scoped, auditable interface to the same warehouse change-set path that
humans use:

```
external agent → MCP tool → module inbound port → warehouse validate/propose → human reviews
```

Product references: [AG-1…AG-3](../../../../docs/product_context/06-prd-v3.md),
[08 §8.4](../../../../docs/product_context/08-architecture-sync-contracts.md#84-mcp-tools),
[05 §5.4](../../../../docs/product_context/05-product-vision.md).

## Responsibilities

- Serve MCP over the chosen transport (HTTP and/or stdio) with tool schemas and descriptions.
- Authenticate **project-scoped tokens** (`oct_…`) and enforce scopes:
  `architecture:read`, `architecture:propose`, `evidence:read`, `template:read`.
- Enforce tenant/project scope on every call; no cross-tenant data.
- Implement tools by delegating to module inbound ports — no business logic duplication:
  - `get_architecture` — graph snapshot.
  - `query_components` — filter by kind/parent/owner/evidence.
  - `list_kinds` / `get_kind` — catalog introspection.
  - `propose_changes` — create a proposal (never apply).
  - `validate_changes` — dry-run validation.
  - `get_evidence` — findings/cost/sync health.
  - `instantiate_template` — proposal from a template (P1).
  - `request_proof` — reserve; returns “not available in MVP” until Phase 3.
- Audit every tool call (actor, tool, args hash, result status, latency, token).
- Return stable, structured errors; never leak internals or another tenant’s data.
- Rate-limit per token/project and cap payload/result size.
- Publish a tool manifest/version for clients.

## Boundaries (what it does not do)

- **Does not apply changes.** No `apply`, `terraform_apply`, `delete`, or cloud tool.
- **Does not touch cloud accounts.** No credentials, no AWS/GCP/Azure SDK calls.
- **Does not implement an agent.** No LangGraph/planning; `agents` is Octopoda’s agent. MCP is a
  transport/tool facade for external agents.
- **Does not own tokens or roles.** `identity` owns authentication/tokens; MCP validates and
  enforces scopes.
- **Does not own graph/catalog/versions/evidence.** It calls their facades.
- **Does not duplicate business rules.** Validation is warehouse validation.
- **Does not expose admin, billing or member management.**
- **Does not accept arbitrary SQL/URLs/tool names.** Tools are a fixed allowlist.
- **Does not store customer data** beyond transient request context/audit references.

## Domain model (planned)

| Type | Meaning | Key rules |
| --- | --- | --- |
| `McpServer` | Transport + tool registry | Versioned tool manifest |
| `ToolDefinition` | Name/schema/description/scope | Immutable per version; no apply tools |
| `ToolCall` | Invocation record | Actor, tool, args hash, result, latency, audit id |
| `ToolResult` | Structured output | Size-limited; scoped; no secrets |
| `McpClient` | Connected client metadata | Name/version; no credentials stored here |
| `TokenScope` | Required scope per tool | Enforced before execution |
| `McpError` | Stable error | Code, message, retryable; no stack traces |

### Tool contract

```json
{
  "name": "propose_changes",
  "description": "Create a proposal from typed change-set operations. Never applies changes.",
  "scope": "architecture:propose",
  "inputSchema": { "type": "object", "required": ["architectureId", "baseRevision", "ops"] },
  "outputSchema": { "type": "object", "required": ["proposalId", "diff", "validation"] }
}
```

Rules:

- Tool names are stable and versioned; removing/renaming a tool is a breaking change.
- Each tool declares exactly one required scope.
- Inputs are validated; unknown fields rejected (no smuggling).
- Results are bounded and paginated where necessary.
- `propose_changes` always creates a **proposal**, never an applied version.
- `validate_changes` is side-effect free.
- No tool accepts a file path, shell command, arbitrary URL or SQL.
- The manifest is tested: every tool has a schema, scope, handler and audit path.

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec` | wired |
| `api/router.py` | Empty router (if HTTP transport is mounted as a route) | empty |
| `api/schemas.py` | MCP request/response if needed | stub |
| `application/services.py` | Tool dispatch, scope, audit | stub |
| `application/commands.py`, `queries.py`, `dto.py` | Tool inputs/outputs | stub |
| `domain/entities.py` | Tool/client/call model | stub |
| `domain/value_objects.py` | Scopes, tool names, errors | stub |
| `ports/inbound.py` | MCP facade (internal) | stub |
| `ports/outbound.py` | Warehouse/catalog/versions/evidence/sync ports | stub |
| `infrastructure/` | Transport, persistence if any | stub |
| `server.py` | MCP server registration/transport | stub |
| `tools.py` | Tool definitions + handlers | stub |
| `adapters/` | Module adapters | empty |

## Public contract (target)

MCP is not REST, but the module may expose an internal facade for tests:

```python
class McpFacade(Protocol):
    def list_tools(self) -> Sequence[ToolDefinition]: ...
    async def call_tool(self, name: str, args: Mapping[str, Any], actor: ActorContext) -> ToolResult: ...
```

Outbound ports: `WarehousePort` (read/validate/propose), `CatalogPort`, `VersionsPort`,
`EvidencePort`, `SyncPort`, `ProjectsScopePort`, `AuditPort`.

## Use cases and business rules

1. **Authenticate** — resolve the `oct_…` token to an `ActorContext`; reject expired/revoked;
   bind to project(s); enforce scopes per tool.
2. **List tools** — return the versioned manifest filtered by the token’s scopes (do not
   advertise tools the caller cannot use).
3. **Call tool** — validate name/args; check scope; enforce project/architecture scope; execute
   via port; cap result size; audit; return structured result.
4. **Read graph** — return a scoped snapshot (optionally filtered); never expose another
   project. Paginate/limit nodes.
5. **Query components** — filters + cursor; return summaries/records; no secrets/computed
   internals that are not public.
6. **Catalog introspection** — list/get kinds, schemas, defaults, connection rules.
7. **Propose changes** — build a change set with `origin: agent`/`mcp`, submit as a proposal;
   return validation/diff/proposal ID. Never apply.
8. **Validate changes** — dry-run; return stable codes/paths; no side effects.
9. **Evidence/sync** — read findings, cost and health scoped to the project.
10. **Instantiate template** — P1; creates a proposal, never a partial graph.
11. **Request proof** — return a stable “not available in MVP” error until Phase 3.
12. **Errors** — stable MCP errors; unauthorized/forbidden; cross-tenant is not found; rate
    limit with retry hint.

## Transport and endpoint

Target deployment: `https://mcp.octopoda.io/v1` (HTTP transport) and optionally stdio for local
clients. The API process may mount the HTTP transport, or a separate process can run it with the
same module ports. The exact URL is deployment configuration; do not hardcode it in clients.

Authentication:

- MCP clients use a project API token (`oct_…`) or OAuth through the chosen identity provider
  (AgentCore Identity later).
- Never accept a user JWT from an untrusted client without the same signature checks as REST.
- Scopes: `architecture:read`, `architecture:propose`, `evidence:read`, `template:read`.
- No `architecture:apply`, no `cloud:*`.

## Events and workflows

No domain events and no Temporal workflows in MVP. Every call is synchronous and audited.
Long-running proposals are validated synchronously (fast) or return a job reference if the
warehouse later makes validation async. Do not start imports/scans from MCP in the MVP.

## Data ownership

None. MCP is a stateless facade. Tokens belong to `identity`; proposals/graph to `warehouse`;
audit events to `audit`. If a call log table is needed, store IDs/hashes/latency only, not
payloads containing customer data.

## Dependencies and collaboration

- **Consumes:** `identity` (token/actor), `projects` (scope), `warehouse` (read/validate/
  propose), `catalog`, `versions`, `evidence`, `sync`.
- **Exposed to:** external MCP clients only. `agents` does not call MCP.
- **Never:** writes graph directly; applies; calls cloud; duplicates validation; stores
  credentials.
- **Shares** the same module inbound ports as REST/agents; if a tool needs a capability that
  only exists in an ORM, add a proper port instead of importing internals.

## Invariants and security

- No apply tool; no cloud tool; no arbitrary code execution.
- Project-scoped tokens; tool-level scopes; tenant scope on every call.
- Every tool call audited (who, what, target, result, latency, request id).
- Results redacted/size-limited; no secrets, tokens, internal stack traces or other tenants.
- Prompt/tool output is untrusted; never execute returned text as a command/URL.
- Rate limits per token/project; concurrency caps.
- Tool schemas are validated; unknown fields rejected.
- A disabled tool returns a policy error, not a “not found” that invites retries.
- Cross-tenant access returns not-found semantics to avoid enumeration.

## Testing focus

- Tool manifest: unique names, schemas, scopes, descriptions, no apply tools.
- Every tool: scope enforcement, tenant scope, valid/invalid args, result size.
- `propose_changes` never applies; `validate_changes` side-effect free.
- Cross-tenant project/architecture IDs → not found.
- Token expiry/revocation; disabled tool; rate limit.
- Audit emitted exactly once per call (including failures).
- Error mapping/stable codes; no internal details.
- Prompt-injection fixture: tool output cannot cause a privileged tool call.
- Result pagination/size caps.
- MCP client compatibility smoke test (Claude Code/Cursor) once transport exists.

## Open questions / next steps

1. **Transport:** HTTP vs stdio vs both. Start HTTP for multi-tenant SaaS; stdio for local dev
   may need a local mode.
2. **Auth for external clients:** project token now; OAuth/AgentCore Identity later. Keep the
   actor resolution behind identity.
3. **Tool versioning:** manifest version + per-tool schema version; how clients negotiate.
4. **Pagination shape:** MCP tools may prefer cursors vs page tokens; align with REST.
5. **Templates/proofs:** P1/Phase 3; keep placeholders returning stable “not available”.
6. **Audit payload retention:** IDs vs full args; security/product decision.
7. **Rate limiting:** per token, per project, per tool; quotas may depend on plan.
8. **Shared tool definitions with `agents`:** avoid duplicated schemas; a small shared contract
   module (not business logic) or generated schemas could help.
9. **Deployment process:** mount in API vs separate service; ensure the same module wiring and
   no second source of truth.

## Related

- [Modules index](../README.md) · [Agents](../agents/README.md) · [Warehouse](../warehouse/README.md)
- [PRD AG-1…AG-3](../../../../docs/product_context/06-prd-v3.md)
- [MCP tools contract](../../../../docs/product_context/08-architecture-sync-contracts.md#84-mcp-tools)
- [Backend architecture](../../../docs/architecture.md)

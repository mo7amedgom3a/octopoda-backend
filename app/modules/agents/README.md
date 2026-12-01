# `agents` module

> **Status (1 Dec 2026): end-to-end on the mock runtime.** Sessions, messages (202), transcript,
> runs, cancel, the agent catalog (`GET /v1/agents`), the recorded/streamed **tool layer**
> (`application/tools.py`: 13 real tools, no apply), the runner (`application/runner.py`: outbox
> `agent.*` events, audit, budgets/timeout) and a deterministic **`mock/` runtime** for A1–A6 + A8
> are live. Request → planner → architect → reviewer → proposal → accept → version works today.
> The LangGraph graphs replace `mock/` behind `ports.outbound.AgentRuntime`; see
> [mock/README.md](mock/README.md). `graph/`, `tools.py` and `workflows/` remain stubs for them.

> **Data layer: implemented (27 Nov 2026).** Domain entities, value objects (enums + JSONB
> documents), ORM rows and mappers exist; see [Data ownership](#data-ownership). Repositories,
> services and routes are still stubs.

Owns **Octopoda's own AI agent**: a LangGraph-based assistant that turns requirements into a
`.octo` proposal, validates it, repairs it, and stages it for a human. The agent **proposes; a
person decides**.

## Why it exists

LLMs are good at structured text and bad at spatial layout. The agent works in the DSL/tool
space, reads only the relevant part of the graph, and emits a change set — never a direct edit
and never a cloud action. Product references: [AG-4/AG-5](../../../../docs/product_context/06-prd-v3.md),
[05 §5.4](../../../../docs/product_context/05-product-vision.md),
[high-level §1](../../../../docs/product_context/high-level.md).

## Responsibilities

- Manage **agent sessions**: create, transcript, state, cancellation.
- Run a deterministic **LangGraph state machine**:
  `load_context → plan → propose → validate → (repair loop) → finalize proposal`.
- Give the model **tools** backed by module inbound ports:
  read graph, query components, catalog introspection, parse/print DSL, validate changes,
  read evidence/sync health.
- Scope context to the project/architecture; never send the whole warehouse or cross-tenant
  data.
- Redact secrets/account IDs and enforce per-run **token budgets** and time limits.
- Produce a **proposal** (change set + rationale + diff) through `warehouse`; the human accepts
  it in the UI.
- Stream progress (`agent.token`, `agent.tool_call`, `agent.tool_result`, `agent.proposal`,
  `agent.done`) over WebSocket.
- Audit every session/tool call/proposal; rate-limit per org/user.
- Handle failure visibly: timeout, budget exhausted, validation loop exhausted, provider error.

## Boundaries (what it does not do)

- **Does not apply changes.** No apply tool, no direct graph write. A proposal is the output.
- **Does not touch a cloud account.** No credentials, no AWS/GCP/Azure API, no Terraform apply.
- **Does not self-approve.** The agent cannot accept its own proposal or bypass approval.
- **Does not own the MCP server.** External agents connect through `mcp`; this module is
  Octopoda's internal agent. They share module facades, not code paths that bypass them.
- **Does not own the graph, versions, evidence or catalog.** It reads via ports and proposes via
  warehouse.
- **Does not push to Git.** Accepted proposals become PRs in `git_integration`.
- **Does not store raw secrets or full plan payloads** in prompts/transcripts.
- **Does not use unbounded autonomy.** Every run has step/token/time limits and an explicit
  stop condition.
- **Does not replace the UI.** The studio renders the proposal/diff and captures approval.

## Domain model (planned)

| Type | Meaning | Key rules |
| --- | --- | --- |
| `AgentSession` | Conversation with a project/architecture | `ags_…`? (define prefix); owner; status; scoped |
| `AgentMessage` | User/assistant/tool message | Persisted for transcript; redacted; ordered |
| `AgentRun` | One execution of the graph | `run_…`?; budget, step count, status, proposal ref |
| `ToolCall` | Tool invocation | Name, args hash, result summary, latency; no secrets |
| `ToolResult` | Structured result | Scoped DTO; size-limited |
| `TokenBudget` | Usage limits | Input/output/total; per-run and per-org caps |
| `RedactionPolicy` | What to remove | Secrets, account IDs, sensitive variables; versioned |
| `ProposalDraft` | Agent output | Ops + rationale + assumptions; becomes a warehouse proposal |
| `ContextSelection` | Graph slice | Nodes/edges/evidence relevant to the request; bounded |
| `AgentStatus` | `idle/running/waiting/needs_review/failed/cancelled` | Visible to the user |

### Agent graph (LangGraph)

```mermaid
flowchart TD
    S([start]) --> C[load context<br/>scope graph + catalog + evidence]
    C --> P[plan<br/>requirements → steps]
    P --> G[propose<br/>generate .octo / ops]
    G --> V[validate<br/>warehouse dry-run]
    V -->|valid| F[finalize<br/>create proposal]
    V -->|errors and budget left| R[repair<br/>fix diagnostics]
    R --> V
    V -->|errors and budget exhausted| E[fail with diagnostics]
    F --> D([done: proposal for human])
    E --> D
```

Rules:

- The graph is deterministic in control flow; the LLM only proposes content.
- Validation is always the warehouse’s `validate_changes` path, not an LLM guess.
- Repair is bounded (e.g. 3 attempts) and must not loop forever.
- The final artifact is a **proposal**, never an applied change.
- Context is selected by relevance (module/architecture + requested nodes), not a full dump.
- The agent may ask a clarifying question instead of guessing (human-in-the-loop node).
- Tool calls are audited and rate-limited; tool output is untrusted data, not instructions.

## Tools (target)

| Tool | Purpose | Source port |
| --- | --- | --- |
| `get_architecture` | Read a scoped graph snapshot | `warehouse` |
| `query_components` | Filter by kind/parent/owner/evidence | `warehouse` |
| `list_kinds` / `get_kind` | Catalog introspection | `catalog` |
| `parse_dsl` / `print_dsl` | Text ↔ ops/graph | `dsl` |
| `propose_changes` | Create a proposal (not apply) | `warehouse` |
| `validate_changes` | Dry-run validation | `warehouse` |
| `get_evidence` | Findings/cost for targets | `evidence` |
| `get_sync_health` | Freshness/conflicts | `sync` |
| `request_proof` | Reserve; returns “not available in MVP” until Phase 3 | proofs (later) |

No tool may be named or implemented as `apply`, `terraform_apply`, `delete_cloud_resource`, or
anything that mutates a cloud account. Tool schemas are part of the public agent contract and
must be versioned/tested.

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec` (workflows not registered yet) | wired |
| `api/router.py` | Empty router | empty |
| `api/schemas.py` | Session/message schemas | stub |
| `application/services.py` | Session, run, proposal use cases | stub |
| `application/commands.py`, `queries.py`, `dto.py` | Intents/reads/outputs | stub |
| `domain/entities.py` | Session, run, message | implemented |
| `domain/value_objects.py` | Budget, redaction, status | implemented |
| `domain/repositories.py` | Persistence ports | stub |
| `ports/inbound.py` | Agent facade | stub |
| `ports/outbound.py` | Warehouse/catalog/dsl/evidence/LLM ports | stub |
| `graph/state.py` | LangGraph state schema | stub |
| `graph/nodes.py` | plan/propose/validate/repair nodes | stub |
| `graph/graph.py` | Compiled `StateGraph` | stub |
| `tools.py` | Tool definitions backed by ports | stub |
| `infrastructure/` | Session persistence, LLM client adapter | stub |
| `workflows/` | Optional durable agent-run workflow | stub |

See [`graph/README.md`](graph/README.md) for the state machine contract.

## Public contract (target)

```python
class AgentFacade(Protocol):
    async def start_session(self, cmd: StartSession) -> AgentSessionDTO: ...
    async def send_message(self, session_id: str, msg: UserMessage, actor: ActorRef) -> RunHandle: ...
    async def get_session(self, session_id: str) -> AgentSessionDTO: ...
    async def cancel(self, run_id: str, actor: ActorRef) -> None: ...
```

Outbound ports:

- `WarehousePort` — read/validate/propose (never apply).
- `CatalogPort` — kinds/rules.
- `DslPort` — parse/print.
- `EvidencePort` / `SyncPort` — evidence/health context.
- `LlmPort` — OpenAI/Bedrock adapter; timeouts, token accounting.
- `RealtimePort` — stream tokens/events.
- `AuditPort`.

## Use cases and business rules

1. **Start session** — requires project/architecture scope and an allowed role; create session;
   no run yet.
2. **Send message** — append user message; start a run with a budget; stream output; enforce a
   single active run per session (or queue explicitly).
3. **Load context** — resolve the architecture; select a bounded graph slice; include catalog
   kinds and relevant evidence; redact before the LLM.
4. **Plan** — produce an explicit plan/assumptions; ask for clarification if the request is
   ambiguous or destructive.
5. **Propose** — emit `.octo` text or typed ops; prefer text for readability + server diff.
6. **Validate** — call warehouse dry-run; collect stable diagnostics.
7. **Repair** — feed diagnostics back, max N attempts; never suppress an error to “succeed”.
8. **Finalize** — create a proposal with title/rationale/assumptions; return the diff; do not
   apply. The UI shows ghost nodes/impact.
9. **Cancel/timeout/budget** — stop cleanly; persist partial transcript; mark the run; no
   proposal on an incomplete run unless explicitly requested.
10. **Transcript** — ordered messages with tool calls/results; redacted; paged if large.
11. **Audit/rate limit** — record session/run/tool/proposal events; per-org/user limits; protect
    against prompt injection and data exfiltration.

## Planned API

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/v1/orgs/{orgId}/projects/{projectId}/agent/sessions` | Start a session |
| `POST` | `/v1/agent/sessions/{sessionId}/messages` | Send a message (202 + stream) |
| `GET` | `/v1/agent/sessions/{sessionId}` | Transcript/state |
| `POST` | `/v1/agent/runs/{runId}/cancel` | Cancel a run |
| `GET` | `/v1/agent/runs/{runId}` | Run status/proposal ref |

WebSocket channel `agent:{sessionId}` streams `agent.token`, `agent.tool_call`,
`agent.tool_result`, `agent.proposal`, `agent.interrupt`, `agent.done`, `agent.error`.

## Events and workflows

| Event | When | Consumers |
| --- | --- | --- |
| `agent.stream` | Token/tool/proposal delta | UI |
| `agent.done` / `agent.error` | Run terminal | UI, audit |
| `proposal.created` | Final proposal | warehouse/UI (emitted by warehouse) |

Optional Temporal workflow: **`AgentRunWorkflow`** for long runs/cancellation/resume. The
LangGraph execution can start as a worker activity; if it needs durable multi-step orchestration,
wrap it in Temporal and keep the graph deterministic. Workflow ID = run ID.

## Data ownership

Implemented in Postgres schema **`agents`** (migration `0002_initial_schema`). The database
stores data only: PKs and indexes, no FKs/CHECKs/triggers/defaults. This module's services
enforce every rule. Design: [data model](../../../docs/data-model.md); columns:
[table reference](../../../docs/data-model-reference.md#agents).

| Table | Entity (`domain/entities.py`) | Row (`infrastructure/models.py`) | Unique indexes |
| --- | --- | --- | --- |
| `agents.knowledge_chunks` | `KnowledgeChunk` | `KnowledgeChunkRow` (PK `id`) | — |
| `agents.messages` | `AgentMessage` | `AgentMessageRow` (PK `id`) | `(session_id, seq)` |
| `agents.runs` | `AgentRun` | `AgentRunRow` (PK `id`) | — |
| `agents.sessions` | `AgentSession` | `AgentSessionRow` (PK `id`) | — |
| `agents.tool_calls` | `ToolCall` | `ToolCallRow` (PK `id`) | — |

## Dependencies and collaboration

- **Consumes:** `warehouse`, `catalog`, `dsl`, `versions`, `evidence`, `sync` (via adapters),
  `identity` (actor), LLM provider, realtime/audit.
- **Exposed to:** UI/API only. No other module should call the agent.
- **Never:** writes graph; calls cloud APIs; approves its own proposal; pushes to Git; imports
  another module's internals.
- **Flow:** UI → agent session → LangGraph → tools → warehouse validate/propose → UI review →
  human accept (warehouse) → optional PR (git_integration).

## Invariants and security

- **Propose only.** No apply tool, no cloud action, no direct DB write.
- Human approval is required; agent cannot approve or merge.
- Zero credentials; no access to tokens, webhook secrets or cloud metadata.
- Redact secrets/account IDs before prompts; transcripts store redacted content.
- Tenant/project scope on every tool call; tool output is data, never instructions.
- Budgets/step/time limits; cancellation; bounded repair loop.
- Audit session/run/tool/proposal events; rate-limit.
- LLM provider calls have timeouts/retries; no prompt/response logged with secrets.
- Context size limited; never send the whole org.
- Model output is untrusted: pass through validation, never execute as code/shell.

## Testing focus

- Graph control flow: valid path, repair loop bounded, validation failure, budget exhaustion,
  cancellation, clarification.
- Tools: schema, scope, no apply tool, arguments validation, output size, error mapping.
- Redaction: secrets/account IDs removed from prompts and transcript fixtures.
- Proposal: created with rationale/diff; never applied; agent cannot accept.
- Budget accounting: input/output tokens, per-run/org caps, stop condition.
- Prompt injection: tool output instructing “apply”/“exfiltrate” is ignored; no tool exists.
- Tenant isolation: another project's nodes/evidence are inaccessible.
- LLM failure/timeout → visible error, no partial proposal.
- Realtime event ordering/dedup; transcript pagination.
- Rate limits.

## Open questions / next steps

1. **Runtime:** in-process LangGraph vs Temporal-wrapped; decide based on expected run duration
   and resumability.
2. **LLM provider routing:** OpenAI direct vs Bedrock/AgentCore; keep behind `LlmPort`; cost and
   data residency (me-central-1) matter.
3. **Session ID prefix:** define (`ags_`/`run_`); avoid collisions with evidence runs.
4. **Human-in-the-loop:** does the agent ask questions synchronously in a run, or end and wait
   for a new message? A `waiting` status is cleaner.
5. **Context retrieval:** graph slice by containment around requested handles vs embeddings/
   search; MVP likely deterministic slice + component query.
6. **Proposal ownership:** agent creates a proposal through warehouse; decide if the agent can
   edit its own open proposal or must create a new one.
7. **Transcript retention:** plan/security requirements; redact tool outputs.
8. **MCP tool reuse:** share tool definitions between `agents` and `mcp` without importing one
   another; consider a small shared contract package or duplicate narrow wrappers.
9. **Guardrails:** prompt-injection detection, output schema enforcement, destructive-op
   warnings; define policy.

## Related

- [Agent graph](graph/README.md)
- [Modules index](../README.md) · [MCP](../mcp/README.md) · [Warehouse](../warehouse/README.md) · [DSL](../dsl/README.md)
- [PRD AG-4/AG-5](../../../../docs/product_context/06-prd-v3.md)
- [Product vision §5.4](../../../../docs/product_context/05-product-vision.md)
- [Backend architecture](../../../docs/architecture.md)

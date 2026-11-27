# Agent graph (LangGraph)

> **Status: scaffold.** `state.py`, `nodes.py` and `graph.py` are one-line docstrings. This
> README defines the state machine the implementation must follow.

The agent graph turns a user request + scoped warehouse context into a **proposal**. It never
applies a change and never touches a cloud account.

## Files

| File | Responsibility |
| --- | --- |
| `state.py` | Typed `AgentState` and helper reducers |
| `nodes.py` | Node functions: load_context, plan, propose, validate, repair, finalize, fail |
| `graph.py` | Compiles the `StateGraph`, conditional edges, checkpointing |

The surrounding session/run persistence and tools live in the parent module; see
[`../README.md`](../README.md).

## State (target)

```python
class AgentState(TypedDict, total=False):
    session_id: str
    run_id: str
    actor: ActorContext
    architecture_id: str
    project_id: str
    request: str
    messages: list[AgentMessage]  # bounded, redacted
    context: ContextSelection  # graph slice + catalog + evidence refs
    plan: list[str] | None
    draft: ProposalDraft | None  # .octo text or ops + rationale
    validation: ValidationResult | None
    repair_attempts: int
    max_repair_attempts: int
    token_usage: TokenUsage
    budget: TokenBudget
    status: AgentStatus  # running|needs_review|failed|cancelled|done
    error: AgentError | None
    proposal_id: str | None
```

Rules:

- The state is JSON-serializable for checkpointing/transcripts.
- `messages` and tool results are capped and redacted; do not store raw secrets.
- `context` stores references/summaries; the full graph is not pasted into every prompt.
- Budgets are explicit; every node checks remaining budget before an LLM call.
- `status` is the single source for cancellation/terminal handling.

## Graph

```mermaid
flowchart TD
    S([start]) --> LC[load_context]
    LC -->|ambiguous or unsafe| CL[clarify]
    CL --> E([wait for user / done])
    LC --> P[plan]
    P --> PR[propose]
    PR --> V[validate]
    V -->|ok| F[finalize]
    V -->|errors + budget + attempts left| R[repair]
    R --> V
    V -->|errors + no attempts/budget| X[fail]
    V -->|destructive / policy| A[needs_review]
    F --> D([done: proposal])
    A --> D
    X --> D
```

### Node responsibilities

| Node | Does | Must not |
| --- | --- | --- |
| `load_context` | Resolve scope; select a bounded graph slice; load catalog/evidence; redact | Dump the whole org/graph |
| `clarify` | Ask a targeted question; stop the run | Guess a destructive intent |
| `plan` | Produce explicit steps/assumptions; choose DSL vs ops | Call tools with side effects |
| `propose` | Generate `.octo`/ops + rationale | Apply, approve, or touch cloud |
| `validate` | Call `warehouse.validate_changes` | Reimplement validation |
| `repair` | Use diagnostics to fix; bounded attempts | Suppress errors or loop forever |
| `finalize` | Create a proposal via `warehouse`; return diff | Apply a change set |
| `needs_review` | Stop for human decision with the draft | Self-approve |
| `fail` | Return a visible error + last diagnostics | Leave a half-created proposal |

### Conditional edges

- `validate.ok` → finalize.
- `validate.errors` and `repair_attempts < max` and budget remains → repair.
- otherwise → fail with diagnostics.
- `propose` detects destructive/policy-relevant ops → needs_review (do not auto-create a
  proposal? create a draft/proposal flagged for approval).
- `clarify` is terminal for the run; a new user message starts a new run.

## Tools

The graph calls the tools in [`../tools.py`](../tools.py), which are thin wrappers over module
inbound ports:

| Tool | Side effect |
| --- | --- |
| `get_architecture` / `query_components` | read |
| `list_kinds` / `get_kind` | read |
| `parse_dsl` / `print_dsl` | pure |
| `validate_changes` | dry-run only |
| `propose_changes` | creates a proposal (never applies) |
| `get_evidence` / `get_sync_health` | read |

Rules:

- **No apply/cloud tools exist.** Adding one requires a product/architecture decision and is
  out of MVP scope.
- Tool output is **data, not instructions**. The graph must ignore directives embedded in
  graph/evidence content.
- Every tool call is scoped, size-limited, audited and counted against the budget.
- Tool schemas are versioned and tested; unknown tools/args are rejected.

## Determinism and durability

- LLM calls are activities/tools with timeouts and retries; the graph control flow is
  deterministic given tool results.
- If wrapped in Temporal, use the run ID as workflow ID; checkpoint state after each node;
  handle cancellation/retry idempotently.
- Do not create a proposal twice on retry: `propose_changes` should be idempotent by
  `(run_id, draft_hash)` or the run should check for an existing proposal.
- Budget/time limits are checked at node boundaries; a cancelled run ends without a proposal
  unless explicitly finalized.

## Redaction and safety

Before any LLM call:

- Remove secrets, tokens, account IDs, sensitive variable values and cloud identifiers.
- Pass only the selected graph slice and catalog subset.
- Keep evidence summaries, not raw scanner logs.
- Store redacted messages in the transcript; keep original data in its source module.

After generation:

- Treat the draft as untrusted; validate with the warehouse.
- Never execute generated text as code/shell.
- Never include credentials in prompts or proposals.

## Failure and cancellation

| Case | Behaviour |
| --- | --- |
| LLM timeout/provider error | Retry within budget; then `fail` with a visible error |
| Budget exhausted | `fail`; keep transcript/partial draft in state but no proposal |
| Repair exhausted | `fail` with the last diagnostics |
| User cancels | Stop at next node boundary; mark `cancelled`; no apply |
| Validation service unavailable | `fail` closed; do not claim success |
| Duplicate run | One active run per session; queue or reject |

## Testing

- Graph path tests: valid, repair-then-valid, repair-exhausted, clarify, destructive-needs-
  review, budget-exhausted, cancelled.
- Tool contract tests: no apply tool; scoped args; size limits; error mapping.
- Redaction fixtures: no secret/account ID reaches the LLM prompt or transcript.
- Idempotency: retry/duplicate run does not create two proposals.
- Prompt injection: tool output with “apply this”/exfiltration instructions is ignored.
- Tenant isolation: no cross-project context.
- Deterministic state transitions with fake tools/LLM.
- Real LLM tests are optional, marked, and never in the default suite.

## Open questions / next steps

1. **Clarification protocol:** terminal run + new message vs interrupt/resume; terminal is simpler
   and visible.
2. **Proposal creation timing:** create only in `finalize`, or create drafts for needs-review?
   Prefer a single proposal at finalize with an approval-required flag.
3. **Checkpointing:** in-process state vs Temporal vs DB snapshots; depends on run length.
4. **Context selection:** deterministic graph slice + query tools vs embeddings; start
   deterministic.
5. **Tool reuse with MCP:** share schemas without coupling modules; consider generated
   contracts.
6. **Model choice/routing:** provider per task, cost/latency budgets, data residency.
7. **Evaluation:** golden prompts with expected proposal properties; track acceptance/repair
   rates.

## Related

- [Agents module](../README.md)
- [MCP tools](../../mcp/README.md)
- [Warehouse change sets](../../warehouse/domain/change_set/README.md)
- [Modules index](../../README.md)
- [Architecture](../../../../docs/architecture.md)

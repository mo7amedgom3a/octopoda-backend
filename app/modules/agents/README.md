# `agents` module

Octopoda's own agents (A1–A8) and the tool layer they share with external agents (MCP). An agent
reads the architecture, its evidence and AWS guidance, and **proposes** changes. A person accepts
every proposal in the studio. There is no apply tool, no cloud credential and no self-approval.

**Status (2 Dec 2026):** **released and evaluated.** Two runtimes sit behind one seam: `langgraph`
(production, model-backed) and `mock` (deterministic, local). The local release runs `langgraph` +
`AGENTS_DURABLE=true` on Temporal, with the Postgres checkpointer tables created at worker start.

- **Durable runs:** Temporal, with a Postgres checkpointer and human-in-the-loop interrupts
  (approval and clarifying question); `scripts/agents_smoke.py` proves the loop.
- **Sandbox verification:** drafts are rendered and checked in the evidence sandbox. The scan image
  has no provider cache, so `tofu init/validate` are reported as **skipped** (fmt + Checkov still
  run) rather than failing the draft.
- **RAG:** pgvector + full-text search over a curated corpus; `workers-ai/@cf/baai/bge-m3`
  (1024 dims, migration `0013`), 66/66 chunks embedded.
- **Safety:** fixtures for prompt injection and redaction.
- **Evals:** a harness with 10 cases; the live run is [docs/agents-eval.md](../../../../docs/agents-eval.md)
  (100% valid-proposal rate on Workers AI llama 3.3 70B).

## The agents

| Code | Kind | What it does | Model tier |
| --- | --- | --- | --- |
| A1 | `planner` | Routes a request to specialists, merges their drafts into **one** proposal, explains it | strong |
| A2 | `chat` | Answers questions with a tool loop (graph, cost, findings, sync, RAG); hands change requests to A1 | fast |
| A3 | `iac` | Designs `.octo` declarations → patch → `compile_dsl` → model-assisted repair (≤3) → ops; explicit removals go through `skills/removal.py` | strong |
| A4 | `security` | Turns open findings into fixes (rule table → candidates the model curates) | strong |
| A5 | `cost` | Cost drivers and savings (Graviton, log retention, NAT advice) with the proposal's delta | fast |
| A6 | `reviewer` | The gate every proposal passes: dry-run validation, unrequested removals, op cap, blast radius; reviews a proposal on request | strong |
| A7 | `classifier` | Retypes imported `generic` components to catalog kinds (`component.retype`) with confidence | fast |
| A8 | `advisor` | Reliability gaps: DLQs, Multi-AZ, backups, deletion protection, single-AZ networks | fast |

## How a run works

```
POST /v1/agent/sessions/{s}/messages (202) ─► RunLauncher
   in-process (AGENTS_DURABLE=false)  │  Temporal AgentRunWorkflow (AGENTS_DURABLE=true)
                                      ▼
AgentRunner: run row · ToolBox (scoped, redacted, recorded) · outbox events · audit · tokens
                                      ▼
AgentRuntime.run(request, tools, emit) ─► LangGraphRuntime (graph/) or MockRuntime (mock/)
```

- **One seam.** `ports/outbound.AgentRuntime` has `name`, `model`, `agents()` and `run()`. The API, persistence,
  streaming, audit and MCP do not change when the runtime changes (`AGENTS_RUNTIME`).
- **Skills.** `application/skills/` holds the deterministic half of every agent:
  - candidates: the IaC recipe book, explicit removals (`removal.py`) and the
    security/cost/advisor rule tables;
  - validation: the A6 gate in `reviewer.gate`, with a single write in `reviewer.submit`;
  - answers when no model is available.

  `mock` runs the skills on their own. `langgraph` lets a model design and curate around them, and
  falls back to them when the model is not configured, fails, returns invalid JSON or the run runs
  out of budget. A run therefore always finishes.
- **Removals.** The IaC model only adds. An explicit "remove `<handle>`" becomes a destructive
  `component.remove` draft (one unambiguous target, no container with live children); the gate
  allows it and a durable run interrupts for approval before proposing.
- **Graph.** `graph/runtime.py` builds one `StateGraph` for all agents (`graph/nodes.py`):

  ```
  route ─┬─ chat ─► END
         ├─ review_only ─► END
         ├─ clarify (interrupt) ─► route
         └─ delegate ⟲ ─► gate ─┬─ approve (interrupt) ─┐
                                 └──────────────────────┴─► finalize ─► summarize ─► END
  ```

  Only `finalize` calls `propose_changes`, once per run. It uses the idempotency key
  `agent-run:{run id}`, so a retried run gets its proposal back.
- **Prompts.** `graph/prompts/*.md` are versioned; `report.promptVersion` is their hash. Every tool
  result and fact reaches the model redacted, truncated and fenced in `<tool_output>` / `<facts>`.
  The system prompt declares fenced text to be data, never instructions.
- **GitHub projects.** A design request can include a public `https://github.com/owner/repository`
  URL. The read-only inspector uses GitHub's API to read the README, manifests, deployment config
  and a bounded set of entrypoints; it never clones or executes repository code. The planner gets
  those files as untrusted, fenced facts, and the transcript cites the repository.
- **Models.** `infrastructure/llm.GatewayModelRouter` routes models per agent. A model prefixed
  `bedrock/` uses the native AWS Bedrock Converse API and the standard AWS credential chain in
  `AWS_REGION`; other model names use the configured OpenAI-compatible provider, OpenRouter, or
  Cloudflare AI Gateway. The model for an agent is the first of these that is set:
  1. `AGENTS_MODELS[agent]`;
  2. its tier, `AGENTS_MODEL_STRONG` or `AGENTS_MODEL_FAST`;
  3. the default model.

  Each call is metered in `agents.llm_calls` (node, model, tokens, latency, cost) against
  `AGENTS_RUN_TOKEN_BUDGET`. Structured output is validated JSON with one repair retry.
- **Streaming.** WebSocket `arch:{arc}` carries these events, each with `sessionId`, `runId` and a `seq` that
  survives retries (`runs.last_seq`):
  - `agent.node`, `agent.token` (the model streams chunk by chunk);
  - `agent.tool_call`, `agent.tool_result`;
  - `agent.proposal`, `agent.interrupt`;
  - `agent.done`, `agent.error`.

## Durable runs (Temporal)

`AgentRunWorkflow` uses workflow id `agent-run-{run id}`. Each segment of a run is one heartbeating
`agents.execute_run` activity.

- **Crash recovery.** The LangGraph state is checkpointed after every node (`AsyncPostgresSaver`,
  schema `agents`, `thread_id = run id`). A worker that dies mid-run is retried, and the retry
  continues from the last checkpoint.
- **Interrupts.** `clarify` (a question) and `approve` (removals) stop the run:
  1. the run becomes `interrupted` and the session `waiting`;
  2. `agent.interrupt` is emitted;
  3. the workflow waits for `POST /v1/agent/runs/{r}/resume {answer?, approve?}`, which sends the
     `resume` signal;
  4. if nobody answers within `AGENTS_INTERRUPT_TIMEOUT_SECONDS`, the run expires.
- **Cancellation.** It works across processes: the runner reads the run row, at most once a second.

In-process runs have no checkpointer, so they never interrupt.

## Tools (`application/tools.py`, versioned contract shared with MCP)

The tool layer has 19 tools, with no apply tool:

- **Read:** `get_architecture`, `inspect_github_repository`, `query_components`, `list_kinds`, `get_kind`, `get_findings`,
  `get_estimate`, `get_proposal_impact`, `get_sync_health`, `get_blast_radius`, `search_knowledge`.
- **DSL:** `parse_dsl`, `compile_dsl`, `validate_changes` (a dry run).
- **Write:** `propose_changes` is the only one. It runs as the agent with the person's role.
- **Sandbox (read-only, nothing stored):**
  - `render_terraform`: deterministic HCL for the head or for the graph a proposal would produce;
  - `sandbox_validate`: `tofu fmt/init/validate`;
  - `sandbox_scan`: the same plus Checkov, with findings pinned to components.

  Both sandbox runs go through the evidence sandbox (`EVIDENCE_SANDBOX_BACKEND`: local, http, or
  the execution engine's `SandboxRunWorkflow`). Each run may start at most
  `AGENTS_SANDBOX_CALLS_PER_RUN` of them.
- **Phase 3 stub:** `request_proof`.

Unknown tools are denied and recorded. Every call is stored in `agents.tool_calls`. MCP scopes for
each tool are in `mcp/domain/value_objects.TOOL_SCOPES`.

## RAG (`search_knowledge`)

**Retrieval** (`application/knowledge.HybridKnowledge`):
- Postgres full-text search (an expression GIN index) and pgvector cosine similarity, fused with
  reciprocal rank fusion.
- It is keyword-only until `AGENTS_EMBEDDING_MODEL` is set.
- When the corpus is empty it falls back to the static corpus.

**Corpus** (`infrastructure/knowledge_corpus/`):
- curated AWS and Well-Architected guidance for the MVP kinds;
- the `.octo` DSL reference;
- one document per catalog kind.

**Ingestion** (`KnowledgeIngestor`) is idempotent: chunks are keyed by content hash, only new
chunks are embedded, and chunks removed from a source are deleted. It runs from
`make agents-ingest`, or weekly through `KnowledgeIngestWorkflow` when
`AGENTS_KNOWLEDGE_INGEST_ENABLED=true`. Recall@5 on the built-in eval set is ≥ 0.8
(`tests/integration/test_agents_knowledge.py`).

## Folder map

| Path | What |
| --- | --- |
| `domain/` | Entities (session, message, run, tool call, LLM call, knowledge chunk), statuses, `AgentKind`, redaction |
| `application/tools.py` | `TOOL_SPECS`, `ToolBox` (scope, allowlist, redaction, quota, recording) |
| `application/runner.py` | `AgentRunner`: one run segment, events, persistence, audit, interrupts; ticket ⇄ JSON |
| `application/sessions.py` | Sessions, messages (202 + Idempotency-Key), resume, cancel, transcript |
| `application/launcher.py` | `RunLauncher`: in-process or Temporal |
| `application/catalog.py` | `AGENT_SPECS` (A1–A8), routing table, titles |
| `application/skills/` | Deterministic skills: intent, iac, security, cost, advisor, classifier, reviewer gate, answers |
| `application/budget.py`, `knowledge.py` | Token meter / budget; RAG chunking, ingestion, hybrid retrieval |
| `graph/` | `LangGraphRuntime`, nodes, state, structured-output schemas, model calls (`Thinker`), prompt context, prompts |
| `workflows/` | `AgentRunWorkflow`, `KnowledgeIngestWorkflow`, activities, worker start hooks |
| `infrastructure/` | ORM rows/repos, model router + embeddings, checkpointer, Temporal launcher, knowledge store, corpus |
| `adapters/` | Tool backends over other modules' ports (warehouse, catalog, dsl, evidence, sync, terraform + evidence sandbox) |
| `mock/` | `MockRuntime` (the skills without a model) and the static knowledge fallback |
| `testing/` | `FakeBackends` + `harness`, runtime contract, scripted model (`fake_llm`), eval harness |

## Configuration

| Setting | Default | Purpose |
| --- | --- | --- |
| `AGENTS_RUNTIME` | `mock` | `langgraph` in staging/production (startup fails without a provider) |
| `AGENTS_MODEL_STRONG` / `AGENTS_MODEL_FAST` / `AGENTS_MODELS` | — | Models per tier / per agent; prefix direct Bedrock IDs with `bedrock/` |
| `AGENTS_MODEL_PRICES` | `{}` | `{"model": [in, out]}` micro-dollars per 1k tokens → `runs.cost_micros` |
| `AGENTS_RUN_TOKEN_BUDGET` | 60000 | Per run; past it the agents finish deterministically |
| `AGENTS_MAX_TOOL_STEPS` | 6 | Model ↔ tool round trips in the chat loop |
| `AGENTS_DURABLE` | false | Temporal `AgentRunWorkflow` + checkpointer + interrupts |
| `AGENTS_CHECKPOINT_DSN` | `DATABASE_URL` | psycopg DSN for the checkpointer |
| `AGENTS_INTERRUPT_TIMEOUT_SECONDS` | 86400 | How long an interrupted run waits |
| `AGENTS_SANDBOX_VERIFY` / `AGENTS_SANDBOX_CALLS_PER_RUN` | false / 2 | Verify every proposal with `tofu validate`; sandbox quota |
| `AGENTS_EMBEDDING_MODEL` | — | `workers-ai/@cf/baai/bge-m3` (1024 dims; migration `0013`) |
| `AGENTS_KNOWLEDGE_INGEST_ENABLED` / `AGENTS_KNOWLEDGE_SCHEDULE_CRON` | false / Mon 03:30 | Weekly corpus ingest |

## Invariants

- Propose-only: one write tool, at most one proposal per run, idempotent per run. A person accepts.
- An agent never has more rights than the person who asked (`runner.agent_actor`).
- No secret or account id reaches a model, is stored or is streamed (`domain/redaction`, tested with fixtures).
- Tool output and component text are data. A fenced injection cannot break out of its fence (tested).
- Every model call, tool call and run is recorded (`llm_calls`, `tool_calls`, `runs`, `audit.events`).

## Tests and evals

- **Runtime contract** (`tests/unit/test_agent_runtime_contract.py`) covers `mock`, `langgraph` (scripted
  model), `langgraph-offline` (no provider) and `langgraph-no-budget`, across every scenario including A7.
- **Unit tests:**
  - `test_agents_langgraph.py`: tool loop, repair, curation, budget, interrupts, crash resume, safety;
  - `test_agents_workflow.py`: Temporal test server;
  - `test_agents_sandbox.py`, `test_agents_knowledge.py`, `test_agents_eval.py`, `test_agents_mock.py`.
- **Integration tests** (Postgres): `test_agents_api.py` (mock lifecycle),
  `test_agents_langgraph_api.py` (LangGraph through the API, `llm_calls`, `seq`, draft render),
  `test_agents_checkpoint.py` (Postgres checkpointer), `test_agents_knowledge.py` (RAG recall),
  `test_mcp_api.py`.
- **Live eval:** `make agents-eval` runs the 10 cases against the configured models and writes
  `docs/agents-eval.md`. The gate is a valid-proposal rate ≥ 70%. **2 Dec 2026:** 10/10 cases, 100%
  valid-proposal rate on `workers-ai/@cf/meta/llama-3.3-70b-instruct-fp8-fast` (1 chat fallback).

## Related

- MCP server: `app/modules/mcp/` (same tool layer through `ports/inbound.AgentToolsPort`).
- Warehouse `component.retype` (A7), `ProposalDraft.idempotency_key`.
- Terraform `DraftRenderPort`, evidence `DraftVerifyPort`.

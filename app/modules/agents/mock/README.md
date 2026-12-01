# `agents/mock` — the deterministic agent runtime

**Why:** the studio, MCP demos and the end-to-end lifecycle need the agents now. The LangGraph
agents are not ready yet. This layer **scripts only the reasoning**. Every action goes through the
real, recorded tools, so the result is a real proposal in the warehouse that a person accepts.

```
request ─► MockRuntime ─► ToolBox (real tools, recorded + streamed) ─► warehouse proposal
                │                                                       │
     keyword intents + rule tables                        person accepts → version → scan → PR comment
```

| Agent | Mock reasoning | Real tools it calls |
| --- | --- | --- |
| A1 `planner` | routing table (`runtime.route`): builds → iac, security/cost/reliability words, "production" → all three | delegates, then `finalize` |
| A2 `chat` | change verb → handoff to planner; otherwise summarizes graph, estimate, findings | `get_architecture`, `get_estimate`, `get_findings`, `search_knowledge` |
| A3 `iac` | recipe book (`iac.plan`): lambda/sqs(+dlq)/s3/rds(+db-subnet-group), placed under valid parents, a VPC+subnet when none exists | `get_architecture`, `parse_dsl`, `compile_dsl` (repair ≤3) |
| A4 `security` | rule → fix table (`security.FIXES`, values follow the catalog JSON schema) | `get_findings`, `get_architecture` |
| A5 `cost` | Graviton (Lambda/RDS), log retention, NAT → gateway-endpoint advice | `get_estimate`, `get_proposal_impact` |
| A6 `reviewer` | gate in `reviewer.finalize`: validation, unrequested removals, op count, blast radius; drops failing ops (≤3 loops) and their notes | `validate_changes`, `get_blast_radius` |
| A8 `advisor` | DLQ for queues, RDS Multi-AZ/backups/deletion protection, single-subnet VPC | `get_architecture` |

`search_knowledge` is backed by `knowledge.StaticKnowledge`, a small public AWS corpus, until RAG exists.

## Swapping in LangGraph (for Adel)

1. Implement `app.modules.agents.ports.outbound.AgentRuntime`:
   - `name` and `model`;
   - `agents()` returning `AgentSpec`s (reuse `mock.runtime.AGENT_SPECS` if the kinds stay the same);
   - `run(request, tools, emit) -> AgentOutcome`.
2. Bind the tools by name: `tools.specs` holds the JSON-schema tool definitions, and
   `await tools.call(name, **args)` runs one. Results are plain dicts, and errors come back as
   `{"error": {...}}`. Don't catch `RunCancelledError`.
3. Stream with `emit.node(...)` (graph steps) and `emit.token(...)` (reply chunks). Tool events
   are emitted for you.
4. Call `propose_changes` once and return `proposal_id` plus a `report`. The keys the studio shows
   are `notes`, `advice`, `review`, `cost` and `plan`.
5. Register it in `app/api/deps.py:build_agent_runtime` and add its name to
   `Settings.agents_runtime`. Nothing else changes: the API, transcripts, tool-call records, audit,
   `agent.*` events and the tests' HTTP contract all stay the same.

## Limits (deliberate)
- Intent parsing is keyword-based. Anything it does not recognize gets the IaC agent with an
  empty plan, and the reply says so.
- Generated `.octo` is placed under the first private subnet and uses fixed defaults.
- A7 (import classifier) is not mocked.

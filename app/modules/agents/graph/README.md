# Agent graph (LangGraph)

`LangGraphRuntime` (`runtime.py`) is the production `AgentRuntime`. One `StateGraph` serves every
agent; per-run collaborators (tools, stream, models, skill context) live in `nodes.RunDeps`, never
in the checkpointed state.

| File | Responsibility |
| --- | --- |
| `runtime.py` | Builds and runs the graph; checkpoint resume (`thread_id = run id`); interrupt → `AgentOutcome.interrupt`; tokens/cost/LLM calls |
| `nodes.py` | `route`, `clarify`, `chat`, `review_only`, `delegate` (+ specialists), `gate`, `approve`, `finalize`, `summarize` |
| `state.py` | `RunState` (JSON-serialisable); drafts as dicts with a list reducer |
| `models.py` | `ModelRouter` protocol, `Thinker` (metered, budgeted, streaming, structured JSON + one repair; never raises) |
| `context.py` | Redaction, truncation, `<tool_output>` / `<facts>` fences, history, tool schemas |
| `schemas.py` | `Route`, `OctoDraft`, `Selection`, `Classifications` |
| `prompts/` | Versioned system prompts (`PROMPT_VERSION` on every report) |

```
route ─┬─ chat ───────────────────────────────────────────────► END
       ├─ review_only ────────────────────────────────────────► END
       ├─ clarify (interrupt) ─► route
       └─ delegate ⟲ ─► gate ─┬─ approve (interrupt) ─┐
                               └──────────────────────┴─► finalize ─► summarize ─► END
```

**How each node uses the model**
- **Route:** the model returns `Route {change, steps, question}`. If its JSON is invalid, routing
  falls back to `skills.intent` and `catalog.route`.
- **Specialists:**
  - iac: the model designs declarations; `skills.iac.build` patches and compiles them, and the model
    gets the diagnostics back for a repair.
  - security, cost, advisor: the model curates the skills' candidates by index.
  - classifier: exact Terraform-type matches are deterministic; the model answers the rest, and
    only catalog kinds at confidence ≥ 0.8 are kept.
- **Gate and finalize:**
  - `gate` is the deterministic reviewer.
  - `approve` interrupts the run when removals would be proposed.
  - `finalize` is the only `propose_changes` call. It then prices the proposal and, with
    `sandbox_verify` on, runs `sandbox_validate`.
- **Chat:** a bounded tool loop with the reply streamed chunk by chunk. Its tools are the chat spec's
  allowlist, and write tools are never bound.

**Rules**
- `RunCancelledError` and LangGraph's interrupt exceptions are never caught.
- An interrupt lives in its own node, because LangGraph re-runs an interrupted node from its start
  on resume.
- Without a checkpointer (in-process runs) interrupts are disabled. A clarifying question is then
  sent as the reply.

# `agents/mock`: the deterministic agent runtime

`AGENTS_RUNTIME=mock` runs the agents with **no model**. It runs the deterministic skills in
`application/skills/` as they are, through the real, recorded tools. The result is a real proposal
in the warehouse that a person accepts. Use it for local development, demos without a provider, and
as the reference the runtime contract is checked against.

The LangGraph runtime (`graph/`) uses the same skills. The model designs, routes, curates and
explains around them, and the runtime falls back to the skills when the model is unavailable.

| Agent | Skill (deterministic reasoning) | Tools it calls |
| --- | --- | --- |
| A1 `planner` | routing table (`catalog.route`) → specialists → `reviewer.finalize` → `answers.summary_text` | via the specialists and finalize |
| A2 `chat` | a change verb hands off to the planner; otherwise `answers.describe` | `get_architecture`, `get_estimate`, `get_findings`, `search_knowledge` |
| A3 `iac` | recipe book (`iac.plan`) → `iac.build` (patch, compile, repair ≤3) | `get_architecture`, `parse_dsl`, `compile_dsl` |
| A4 `security` | rule → fix table (`security.FIXES`) | `get_findings`, `get_architecture` |
| A5 `cost` | Graviton (Lambda/RDS), log retention, NAT advice | `get_estimate`, `get_architecture` |
| A6 `reviewer` | `reviewer.gate` (validate, removals, op cap, blast radius) + `submit` | `validate_changes`, `get_blast_radius`, `propose_changes`, `get_proposal_impact` |
| A7 `classifier` | `classifier.classify`: `generic` + known Terraform type → `component.retype` | `get_architecture`, `list_kinds` |
| A8 `advisor` | DLQs, Multi-AZ, backups, deletion protection, single-subnet VPCs | `get_architecture` |

`knowledge.StaticKnowledge` is the small static corpus. `search_knowledge` falls back to it when
the RAG table is empty.

**Limits:** intent parsing is keyword-based, and the recipe book only knows the MVP kinds. Use the
LangGraph runtime for anything open-ended.

# `dsl` — build plan and result

**Status:** delivered 30 Nov 2026 (A-DSL-01…09) · **Contract:** [README.md](README.md) ·
**Phases:** spec → lexer → parser → semantics → printer → compiler → port/API → language spec →
property tests · **Specs:** [PRD §3.2, AU-1/AU-2](../../../../docs/product_context/06-prd-v3.md),
[backend-remaining §2.1](../../../../docs/backlog/backend-remaining.md#21-dsl--moved-from-adel-highest-shared-blocker)

## Goal

`.octo` text ⇄ warehouse graph, stateless. Text → typed warehouse ops + `OCTO_DSL_*` diagnostics
with line/column. Graph/version → canonical text. Never applies. This unblocks the IaC agent
(A-AG-03/06), MCP generation and FE-04.

## Exit gates

| # | Gate | Test |
| --- | --- | --- |
| 1 | Alias table covers every catalog kind, no duplicates | `test_dsl_lexer_parser.py::test_alias_table_covers_every_catalog_kind_without_duplicates` |
| 2 | Malformed input never raises; stable codes; partial AST | `test_malformed_input_never_raises_and_reports_a_stable_code`, `test_parser_never_raises_on_arbitrary_text` |
| 3 | Semantic errors on the exact token | `test_dsl_semantics.py` |
| 4 | `print(import(orders-infra))` == golden; round-trip; idempotent | `test_orders_infra_import_prints_the_golden_file`, `test_print_parse_round_trip_and_idempotence` |
| 5 | One-line edit → one op; rename keeps id; ops are warehouse `ChangeOp`s | `test_one_line_edit_is_one_op`, `test_rename_keeps_the_id_and_is_idempotent`, `test_every_emitted_op_is_a_valid_warehouse_change_op` |
| 6 | Compiled ops move the graph exactly to the text | `test_applying_the_compiled_ops_reaches_the_text` (Hypothesis) |
| 7 | API: import → print → edit → compile → change set → print; 409/404/403/413 | `tests/integration/test_dsl_api.py` |
| 8 | OpenAPI + generated client compile | `make openapi`, `OPENAPI_URL=../octopoda-backend/openapi.json pnpm gen:api && pnpm typecheck build` |

## Starting point

| Item | State |
| --- | --- |
| Module | Scaffold: docstring stubs, empty router, already in `MODULE_NAMES` and the import-linter contracts |
| Grammar | Conflict in the product docs (standalone indentation vs Mermaid superset). **Decided: standalone** |
| Aliases | None anywhere (`kind_mappings` is canonical-kind → type, not short names) |
| Rename | No warehouse rename op; a rename is `component.update /handle` |
| Hypothesis | Not a dependency (added) |

## Decisions

| # | Decision | Why |
| --- | --- | --- |
| L1 | One statement per line; indentation (spaces) = containment; lexer returns lines, not INDENT/DEDENT | The language is line-shaped; simpler recovery |
| L2 | Kind token = DSL short alias or the catalog type key; the alias table lives in the DSL domain, with a coverage test against the catalog | Aliases are an authoring concern; the catalog stays Terraform-aligned |
| L3 | Keys are catalog attribute names; dotted keys for nested objects; values are bare/typed words, JSON strings or JSON literals; bare key = `true` | Lossless for imported overrides; no per-kind positional rules |
| L4 | Only overrides are printed | Defaults belong to the catalog |
| L5 | Intents: the 11 internal values; coarse aliases accepted on parse; printer emits internal values | One vocabulary; readable input |
| L6 | Rename: explicit `was <old>` clause or the request's `renames` map; an already-applied rename is a no-op | Text alone cannot tell a rename from delete + add |
| L7 | Comments dropped on print | Keeps the AST simple (documented) |
| L8 | Optional header; a mismatch with the target is a warning | Architecture metadata is owned by `projects` |
| L9 | DSL-owned fields: handle, kind, parent, owner, overrides, edges. Never touched: `name, tags, ownership, sourceRefs, extensions` | No silent loss of import data (I10) |
| **L10** | **Companions are printed** as normal nodes with `of <owner>` (the plan said "hidden, not printed") | The import parents `rds` to its companion `db-subnet-group` and `listener` to its owner `lb`, and companions carry config (SG rules, listener). Hiding them broke round-trips |
| L11 | Limits: 256 KB, 2,000 declarations, depth 12 → 413; 500 ops → diagnostic | Parser abuse; warehouse op cap |
| L12 | Compile dry-runs through `WarehousePort.validate` and maps `/ops/{i}` issues back to source spans | The editor shows warehouse rules on the right line; the warehouse stays authoritative |
| L13 | No `baseRevision` in the compile request; the response returns the revision the ops were computed against | The warehouse already returns 409 on a stale submit; one source of truth |
| L14 | `/v1/dsl/print` replaced by `GET /architectures/{a}/dsl` and `GET …/versions/{v}/dsl` | The printer needs a stored graph, not a client-supplied one |
| L15 | Temp ids `h:<handle>` (hashed above 64 chars) | Deterministic; within the warehouse's temp-id limit |
| L16 | Regexes use `fullmatch` | `^…$` with `.match` accepts a trailing `\n` (found by Hypothesis on a value `":\n"`) |
| L17 | The lexer splits on `\n` only | `str.splitlines` also splits on U+2028/`\x85`/`\x0c`, which can appear inside a quoted value |

### Change outside the module

- `warehouse/domain/change_set/ops.py`: `ComponentReparent.parent_id` is now `UUID | str | None`.
  The pipeline already resolved temp ids for reparents (reparents apply after adds), but the op
  type rejected them, so "move a function into a subnet declared in the same edit" was
  impossible. Covered by `test_warehouse_plan.py::test_reparent_into_a_component_added_in_the_same_change_set`.

## Result

6 routes (OpenAPI 58 → 64), 12 domain/application files, 3 adapters, `DslPort` in `app/api/deps.py`
(`get_dsl_port`, `build_dsl_port`). Tests: 4 unit files, 1 property file and 1 integration file
(~124 new tests). `make lint test`: 853 passing.

## Follow-ups (not blocking)

- Warehouse handle validation uses `_HANDLE_PATTERN.match` with `$`, so it accepts a trailing
  `\n` (`"orders\n"`). Switch it to `fullmatch`.
- Catalog companion handle templates use `_` (`{{handle}}_role`), which the handle regex rejects.
  The importer generates its own handles, so nothing breaks today.
- FE-04 can now register `GET /v1/dsl/language` and wire compile → change set.

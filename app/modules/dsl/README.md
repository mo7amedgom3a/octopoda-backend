# `dsl` module

> **Status: implemented (A-DSL-01…09, 30 Nov 2026).** Owner: Mohamed (moved from Adel). Build
> record and decisions: [PLAN.md](PLAN.md). Golden file:
> [`examples/orders-infra/orders.octo`](../../../examples/orders-infra/orders.octo).

`.octo` is the text form of the architecture graph. The module is **stateless**: text in →
diagnostics + warehouse ops out; graph in → canonical text out. It never applies anything: the
editor submits the ops as a change set (`source.component = "dsl"`), and agents hand them to
`WarehousePort.propose`.

## Why it exists

LLMs write structured text better than they place boxes; engineers want something diffable in
Git; reviewers want to read a system in one screen. The server stores the **graph**; text is a
projection that round-trips losslessly for every field the DSL owns.

## Language (v0)

```text
# orders.octo
architecture orders-api

vpc main cidr_block=10.0.0.0/16
  subnet private-a cidr_block=10.0.2.0/24
    lambda orders memory_size=1024 runtime=python3.12
    db-subnet-group orders-db-subnets of orders-db
      rds orders-db engine=postgres instance_class=db.t4g.medium multi_az
iam-role orders-role of orders
s3 invoices
sqs orders-dlq

orders -> invoices : writes_to [s3:PutObject]
orders -> orders-db : reads_writes postgres:5432
orders -> orders-dlq : publishes_to
```

| Construct | Syntax | Notes |
| --- | --- | --- |
| Header | `architecture <name>` | Optional, first statement. A name that differs from the target architecture is a warning. |
| Component | `<kind> <handle> [of <owner>] [was <old>] key=value…` | One per line. **Indentation (spaces) = containment.** |
| Kind | short alias or the catalog type key | `vpc subnet igw nat route-table sg sg-rule lb listener target-group lambda iam-role log-group rds db-parameter-group db-subnet-group s3 sqs generic`; also `alb nlb db bucket queue function security-group`. Full keys (`aws_lambda_function`) always work. |
| Handle | `[a-z0-9]([a-z0-9-]*[a-z0-9])?`, ≤128 | The identity. Unique per architecture. |
| `of <owner>` | companion | The component is a companion of `<owner>` (`ownedById`). The owner's kind must declare it. Ownership cannot change by an edit. |
| `was <old>` | rename | Keeps the component id (`component.update /handle`). Once applied, the clause is a no-op, so it can stay in the text. |
| Attribute | `key=value`, bare `key` = `true` | Keys are catalog (Terraform) attribute names. `a.b=1` writes nested objects. No spaces around `=`. |
| Value | `word` · `"string"` · `123` · `1.5` · `true/false/null` · JSON `[…]` / `{…}` | Bare words are typed (`1024` is a number, `"1024"` a string). Lists and non-flat objects use JSON. |
| Edge | `a -> b : <intent> [action, …] [proto:port] key=value…` | Column 1 only. Intents: the 11 internal values (`routes_to`, `writes_to`, …) or aliases (`route invoke read write read-write trigger publish subscribe identity secured egress`). Trailing attrs are the edge `config`. |
| Comment | `# …` | Dropped on print. |

**Only overrides are written.** Catalog defaults are never printed. **No coordinates.** Layout
lives in `layout`.

**Canonical print:** depth-first containment, two spaces per level, siblings sorted by handle,
attributes sorted by key, nested objects flattened to dotted keys, `true` printed bare, then a
blank line and edges sorted by (source, target, intent). `print(parse(print(g))) == print(g)`.

**What the DSL owns:** handle, kind, parent, owner, overrides, and edges (intent, actions,
protocol, port, config). Compile never touches `name`, `tags`, `ownership`, `sourceRefs` or
`extensions`, and never unsets an override key that cannot be written as a DSL key.

**Limits:** 256 KB of text, 2,000 declarations, nesting depth 12, and 500 ops per compile. Above
these the API returns **413** `OCTO_DSL_413_TOO_LARGE`, or `OCTO_DSL_COMPILE_TOO_MANY_OPS` for
the op limit.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/v1/dsl/parse` | `{text, architectureName?}` → outline + syntax/catalog diagnostics |
| `POST` | `/v1/dsl/format` | Canonical text (invalid text comes back unchanged, with diagnostics) |
| `GET` | `/v1/dsl/language` | Editor spec: kinds, attributes (type/enum/default), parents, companions, connection rules, intents, Monarch tokenizer |
| `POST` | `/v1/architectures/{a}/dsl/compile` | `{text, renames?}` → `{ok, baseRevision, ops, summary, diagnostics}`. **Never applies.** |
| `GET` | `/v1/architectures/{a}/dsl` | Head as `{architecture, revision, text}`, with `ETag` (304 on `If-None-Match`) |
| `GET` | `/v1/architectures/{a}/versions/{v}/dsl` | Version as `text/plain` |

Diagnostics always come back in a 200 body. Only auth, tenancy (404 cross-tenant) and the size
limit are HTTP errors. Reading requires viewer or the `arch:read` token scope. Compile
dry-runs the ops through the warehouse (`WarehousePort.validate`) and maps each issue
(`/ops/{i}/…`) back onto the source line as `OCTO_DSL_COMPILE_WAREHOUSE`, with the warehouse
code in `data.warehouseCode`.

**Save flow (editor):** `compile` → `POST /v1/architectures/{a}/change-sets` with
`{baseRevision, source: {component: "dsl", ref: "orders.octo:14"}, ops}`. A newer head returns the
warehouse's `409 OCTO_WH_409_STALE_REVISION`; recompile and resubmit. Ops use public ids
(`cmp_…`, `edg_…`); new components get deterministic temp ids (`h:<handle>`).

**Agents (`DslPort`, `app/api/deps.py: get_dsl_port / build_dsl_port`):** `parse`, `format`,
`compile(org, arch, text)` → ops with UUID strings (feed them to `WarehousePort.propose`),
`print_head`, `print_version`. Callers resolve tenancy first.

## Diagnostic codes (stable; add, never rename)

| Group | Codes |
| --- | --- |
| Lexer | `OCTO_DSL_LEX_TAB`, `_UNTERMINATED_STRING`, `_BAD_JSON`, `_UNEXPECTED_CHAR` |
| Parser | `OCTO_DSL_PARSE_INDENT`, `_EXPECTED_HANDLE`, `_BAD_HANDLE`, `_BAD_KEY`, `_EXPECTED_VALUE`, `_DUPLICATE_KEY`, `_BAD_EDGE`, `_EDGE_INDENT`, `_HEADER`, `_UNEXPECTED_TOKEN` |
| Semantics | `OCTO_DSL_SEM_UNKNOWN_KIND`, `_UNKNOWN_KEY`, `_TYPE` (enum miss = warning), `_INVALID_PARENT`, `_DUPLICATE_HANDLE`, `_UNKNOWN_HANDLE`, `_INVALID_EDGE`, `_INVALID_INTENT`, `_INVALID_ACTION`, `_DUPLICATE_EDGE`, `_UNKNOWN_OWNER`, `_INVALID_OWNER`, `_HEADER_MISMATCH` (warning) |
| Compile | `OCTO_DSL_COMPILE_UNKNOWN_RENAME`, `_RENAME_CONFLICT`, `_KIND_CHANGE`, `_OWNER_CHANGE`, `_TOO_MANY_OPS`, `_WAREHOUSE` |

Each diagnostic has `line/column/endLine/endColumn` (1-based, end exclusive), a `severity`, and
an optional `fix` (`replace`, `didYouMean`, `choices`, `example`).

## Folder map

| Path | Purpose |
| --- | --- |
| `domain/lexer.py` | Line-oriented tokenizer with spans (`\n` only ends a line) |
| `domain/parser.py` | Lines → AST; indentation → containment; never raises, recovers per line |
| `domain/ast.py` | `Document`, `NodeDecl`, `EdgeDecl`, `Attr`, `attrs_to_overrides` |
| `domain/kinds.py` | Alias table, intent aliases, `DslKind`, `KindIndex` |
| `domain/semantics.py` | Catalog checks that mirror the warehouse rules |
| `domain/graph.py` | Neutral `GraphModel` (from the warehouse head or a version snapshot) |
| `domain/printer.py` | Graph → canonical text |
| `domain/compiler.py` | Document vs graph → minimal ops + source spans; `document_graph` |
| `domain/diagnostics.py` | `Span`, `Diagnostic`, codes |
| `application/services.py` | `DslService` (implements `DslPort`); limits; warehouse issue mapping |
| `application/language.py` | Editor language spec + Monarch tokenizer |
| `application/policy.py`, `errors.py` | Read authz, limits, `OCTO_DSL_403/404/413` |
| `ports/inbound.py` | `DslPort` + DTOs |
| `ports/outbound.py` | `DslCatalog`, `DslGraphReader`, `DslValidator` |
| `adapters/` | Catalog, warehouse (head + validate), versions (snapshot) adapters |
| `api/` | Routes and camelCase schemas (`public_op` encodes ids) |

No tables, no events, no workflows. Parsing and printing are pure and synchronous.

## Boundaries

- Never writes the graph and never owns a second representation (no `dsl_documents` table).
- Does not own kinds (catalog), graph rules (warehouse: authoritative validation, revision,
  authority, conflicts), HCL (terraform) or layout.
- Does not render Monaco. The frontend registers the spec from `GET /v1/dsl/language`.

## Tests

- `tests/unit/test_dsl_lexer_parser.py`: tokens and positions, containment, 20 malformed inputs.
- `tests/unit/test_dsl_semantics.py`: the real catalog; each error on the exact token.
- `tests/unit/test_dsl_printer_compiler.py`: golden file, canonical scalars, minimal ops,
  renames, reparent into a new container, and a contract test that every op validates as a
  warehouse `ChangeOp`.
- `tests/unit/test_dsl_properties.py` (Hypothesis): the parser never raises;
  `parse(print(g)) == g`; `compile(print(g), g) == []`; `apply(g1, compile(print(g2), g1)) == g2`.
- `tests/unit/test_dsl_service.py`: warehouse issue → line mapping, limits, printing, language
  spec.
- `tests/integration/test_dsl_api.py`: import → print == golden → edit → compile → change set;
  stale 409; cross-tenant 404; token scopes; 413.

## Not in v0

Mermaid import/export, comment preservation, multi-architecture files, and `provider/region`
header lines.

## Related

- [Modules index](../README.md) · [Catalog](../catalog/README.md) · [Warehouse](../warehouse/README.md)
- [PRD AU-1/AU-2](../../../../docs/product_context/06-prd-v3.md) ·
  [backend-remaining §2.1](../../../../docs/backlog/backend-remaining.md#21-dsl--moved-from-adel-highest-shared-blocker)

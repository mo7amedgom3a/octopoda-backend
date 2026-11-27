# `dsl` module

> **Status: scaffold.** Registered as the `dsl` context. The lexer, parser, printer, AST and
> diagnostics files are docstring stubs. This README is the design contract.

Owns **OctoDSL**, the text form of the architecture graph: an indentation-aware lexer, parser,
printer and diagnostics for `.octo` files. It is the code-first authoring surface and the cheap,
agent-friendly representation of the graph.

## Why it exists

LLMs write structured text better than they place boxes; engineers want something diffable in
Git; reviewers want to read a system in one screen. `.octo` is the shared language:

- **Humans** edit it in the web code panel, IDE, or Git.
- **Agents** read/write it through MCP/CLI and let the server diff it.
- **The canvas** can round-trip the same graph without a second source of truth.
- **The server** stores the graph, not the text; text is a projection.

Product references: [PRD AU-1/AU-2](../../../../docs/product_context/06-prd-v3.md),
[high-level §3](../../../../docs/product_context/high-level.md),
[08 §9 component matrix](../../../../docs/product_context/08-architecture-sync-contracts.md#9-component-matrix).

## Responsibilities

- Tokenize `.octo` with indentation significance and line/column tracking.
- Parse into an AST: architecture header, containment tree, node declarations, edge
  declarations, referenced projects/external nodes.
- Validate syntax + catalog semantics enough to produce **typed change-set ops**; deeper graph
  validation remains in `warehouse`.
- Print a graph back to canonical `.octo`, emitting **only non-default overrides**, stable
  ordering and stable handles.
- Provide diagnostics with line/column and stable codes; never throw raw parser exceptions at
  the API.
- Guarantee round-trip fidelity: `parse(print(graph))` equals the graph modulo IDs/layout.
- Support text diffing as the basis for change sets (added/updated/removed nodes/edges).
- Provide parse/print APIs for the editor and agents.
- Handle Mermaid compatibility/import/export only if the product decision selects it (see open
  questions).

## Boundaries (what it does not do)

- **Does not own the graph or persist it.** The warehouse is the source of truth; the DSL
  module parses/prints and asks warehouse to apply/read.
- **Does not apply changes directly.** A valid text edit becomes a change set through
  `warehouse`.
- **Does not own catalog definitions.** It reads kind IDs, defaults, allowed parents and edge
  rules from `catalog`.
- **Does not generate HCL.** `terraform` renders HCL; the DSL is not a Terraform generator.
- **Does not store coordinates/layout.** No positions in `.octo`; layout is separate.
- **Does not contain graph business rules** (revision, authority, conflicts). It reports syntax
  and catalog/schema issues; warehouse decides.
- **Does not render the canvas, Monaco grammar or syntax themes.** Those are frontend concerns
  (the frontend may share a grammar/schema).
- **Does not run scanners or imports.** It may parse imported text only when invoked by another
  module.

## Language (MVP)

```text
architecture orders-api
  provider aws  region me-central-1  env prod

vpc main 10.0.0.0/16
  subnet public-a  public  az=a
    alb web
  subnet private-a  private  az=a
    lambda orders     runtime=python3.12 memory=1024
    rds    orders-db  engine=postgres16 class=db.t4g.medium multi_az

s3  invoices    versioning lifecycle.glacier=90d
sqs orders-dlq

web    -> orders      : https
orders -> invoices    : write [s3:PutObject]
orders -> orders-db   : read-write postgres:5432
orders -> orders-dlq  : on-failure
```

Rules:

- **Indentation = containment.** Nesting must satisfy the catalog’s allowed parents.
- **`kind name key=value`** declares a node. Keys/values are validated by the catalog schema.
- **Only non-default values are written.** Defaults come from the catalog.
- **`a -> b : intent [actions]`** declares an edge. Intent maps to the catalog/warehouse edge
  vocabulary; actions are IAM hints only when valid for the target kind.
- **No coordinates.** Layout lives elsewhere.
- **Stable handles.** A rename emits a rename operation/moved block; it is not delete+create.
- **Comments** (`#` or the chosen syntax) are preserved only if the AST supports it; otherwise
  document that they are discarded on print.
- **Errors** carry line/column + stable code; an invalid edit never corrupts the stored graph.
- **Unknown kinds** are a diagnostic, not a silent drop; imports may map them to `generic`
  via a separate path.

> **Grammar conflict in the product docs:** the PRD/high-level show a standalone indentation
> language; another proposal makes OctoDSL a strict superset of Mermaid with `%%@` directives.
> The implementation folder suggests the standalone form. Pick one before writing the parser
> (ADR D1/D2 adjacent). This README describes the standalone indentation form as the MVP.

## Folder map

| Path | Purpose | Status |
| --- | --- | --- |
| `module.py` | `ModuleSpec` | wired |
| `api/router.py` | Empty router | empty |
| `api/schemas.py` | Parse/print request/response | stub |
| `application/services.py` | Parse/print/diff use cases | stub |
| `application/commands.py`, `queries.py`, `dto.py` | Intents/reads/outputs | stub |
| `domain/lexer.py` | Indentation-aware tokenizer | stub |
| `domain/parser.py` | Tokens → AST → ops | stub |
| `domain/ast.py` | AST types | stub |
| `domain/printer.py` | Graph → canonical text | stub |
| `domain/diagnostics.py` | Line/col, codes, severity | stub |
| `domain/entities.py`, `value_objects.py` | AST-related domain types | stub |
| `domain/exceptions.py` | Stable codes | stub |
| `ports/inbound.py` | Parse/print facade | stub |
| `ports/outbound.py` | Catalog/warehouse ports | stub |
| `infrastructure/` | No persistence expected; mapper if needed | stub |
| `adapters/` | Catalog/warehouse adapters | empty |

## Public contract (target)

```python
class DslFacade(Protocol):
    async def parse(self, request: ParseRequest) -> ParseResult: ...
    async def print(self, snapshot: GraphSnapshotDTO) -> str: ...
    async def diff(self, architecture_id: str, text: str, base_revision: int) -> DslDiff: ...
```

`ParseResult` contains the AST/ops plus diagnostics; it does **not** apply. `DslDiff` describes
added/updated/removed nodes/edges so warehouse can build a change set. The print side accepts a
canonical graph snapshot, not an ORM object.

## Use cases and business rules

1. **Parse text** — tokenize, parse, resolve handles to stable IDs if a current graph is
   supplied, validate syntax/catalog, return AST + ops + diagnostics. Never persist.
2. **Print graph** — deterministic canonical text; only non-default overrides; stable ordering
   (containment tree, then globals), stable handles; no coordinates; quote keys/values when
   needed.
3. **Save an edit** — parse + diff against the base revision, then submit a change set through
   `warehouse`; on validation failure, return diagnostics and keep the last valid graph. The
   API must not partially apply.
4. **Rename** — preserve stable IDs; emit rename ops/moved metadata; do not delete/recreate.
5. **Format** — idempotent canonical formatting; comments documented behavior.
6. **Explain errors** — line/col, code, message, suggestion; multiple diagnostics; parse
   recovery where safe.
7. **Round-trip** — property: `parse(print(graph)) == graph` modulo IDs/layout; canonical text
   is stable across runs.
8. **Mermaid** — if enabled, import heuristics and export only; never make Mermaid the stored
   source.

## Planned API

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/v1/dsl/parse` | Parse `.octo` → graph ops + diagnostics (no apply) |
| `POST` | `/v1/dsl/print` | Graph/version snapshot → canonical `.octo` text |
| `GET` | `/v1/orgs/{orgId}/architectures/{a}/versions/{v}/dsl` | Version as `text/plain` |
| `POST` | `/v1/dsl/format` | Canonical formatting (P1) |

A save is a `POST /architectures/{a}/changesets` with `origin: "dsl"` and the generated ops,
not a special persistence endpoint.

## Events and workflows

No domain events and no Temporal workflows. Parsing/printing is fast and synchronous. Deep
validation (sandbox plan/scanners) happens after apply in `evidence`.

## Data ownership

None. The DSL module is stateless: text in, AST/ops out; graph in, text out. Do not add a
`dsl_documents` table that competes with the graph. Version text is rendered on read from a
snapshot.

## Dependencies and collaboration

- **Consumes:** `catalog` (kinds/defaults/parents/edges), `warehouse` (read graph / submit change
  set), `projects` (scope via warehouse/API).
- **Exposed to:** frontend editor/API, `agents` (read/write proposals), `mcp` (propose/validate
  text), `versions`/`terraform` (print/read via API), `ui_schema` (text view maybe).
- **Never:** writes graph tables, owns a second representation, or imports warehouse internals.
- **Flow:** editor → `POST /dsl/parse` (diagnostics) → `POST /changesets` (warehouse) → version
  → `GET version/dsl` for display.

## Invariants and security

- Text is a projection; the graph is the source of truth.
- Invalid edits never corrupt the graph; no partial apply.
- Only non-default overrides are printed; defaults come from the catalog.
- Stable handles/IDs; rename ≠ delete/recreate.
- No coordinates in text.
- Diagnostics expose no secrets; error messages are safe to return to users.
- Size/complexity limits on input (nodes, nesting) to prevent parser abuse.
- No filesystem/network I/O in lexer/parser/printer; pure functions for testability.

## Testing focus

- Property-based round-trip for all 8 kinds and combinations.
- Golden files: sample systems parse/print deterministically.
- Indentation/containment errors: wrong nesting, missing parent, mixed tabs/spaces.
- Catalog validation: unknown kind, bad key/type, invalid parent, invalid edge intent.
- Edge parsing: intents, actions, protocols/ports, comments/blank lines.
- Rename emits stable IDs/moved metadata.
- Diagnostics line/column accuracy and multiple errors.
- Fuzz the lexer/parser for crashes; bound input size.
- No graph mutation on parse/print calls (stateless).

## Open questions / next steps

1. **Grammar form** (critical): standalone indentation language vs Mermaid superset with `%%@`
   directives. Decide before implementation; the folder scaffolds the standalone form.
2. **Comments:** preserve or drop on print? If preserved, the AST needs comment trivia.
3. **Edge vocabulary:** align the textual intent (`write`, `read-write`, `on-failure`,
   `https`) with the canonical edge intent enum (D2).
4. **Kind naming:** align `lambda`/`rds` tokens with canonical `aws_*` IDs + aliases (D1).
5. **Mermaid:** is import/export in MVP? The old plan says export only; high-level says import
   heuristics. Clarify.
6. **Canonical ordering:** tree order then globals, or alphabetical? Stable either way; document
   it for diff quality.
7. **Multi-architecture files:** one file per architecture in MVP? Decide.

## Related

- [Modules index](../README.md) · [Catalog](../catalog/README.md) · [Warehouse](../warehouse/README.md)
- [High-level authoring model](../../../../docs/product_context/high-level.md)
- [PRD AU-1/AU-2](../../../../docs/product_context/06-prd-v3.md)
- [Backend architecture](../../../docs/architecture.md)

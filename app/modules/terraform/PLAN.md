# `terraform` module — build plan (P4: M-INT-02 → M-TF-01)

**Status:** proposed (29 Nov 2026) · **Prereq:** P2 (proposal path) **done**, P3 **done**
**Tickets:** M-INT-02 (3 h) → M-TF-01 (10 h) · **Phase:** P4 in
[mvp-execution-plan.md](../../../../docs/backlog/mvp-execution-plan.md)
**Contract:** [README](README.md) · [08 §4.3](../../../../docs/product_context/08-architecture-sync-contracts.md) ·
[08 §5 adapter contract](../../../../docs/product_context/08-architecture-sync-contracts.md#5-adapter-contract)

## Goal

A real `plan.json` becomes a reviewable graph through the **normal proposal path**: upload → job →
sanitize → map → propose → a person accepts → a new version. No route writes graph tables, and no
secret or account id lands in the database.

## Success criteria (verifiable)

| # | Gate |
| --- | --- |
| AC1 | `POST /v1/projects/{p}/imports` with the `orders-infra` plan → `202 {importId}`; the job reaches `succeeded` |
| AC2 | `GET /v1/imports/{id}` → `coverage.supported ≥ 90%`, `unmapped = ["aws_cloudwatch_dashboard"]`, `changeSetId` set |
| AC3 | `GET /v1/proposals/{p}` → a diff with ~15–20 added components, every op `component.add`/`edge.add` |
| AC4 | Accepting it applies at the head and creates **version 2**; the WS client receives `graph.patched` |
| AC5 | The same `Idempotency-Key` yields **one** job (second call returns the same id, `202`) |
| AC6 | No secret, no 12-digit account id in `import_jobs`, `proposals`, `change_sets` or `revisions` (scanned, not assumed) |
| AC7 | `make lint test` green (445 → ~470), `make openapi` + `pnpm gen:api` + `pnpm typecheck` clean, no migration |

## Starting point (verified)

| Thing | State |
| --- | --- |
| Baseline | `make test` = **445 passed**, lint/mypy/import-contracts green, 34 API paths |
| Domain | `ImportJob`, `ExportJob`, `FileOwnership` entities; `Coverage`, `UnmappedResource`, `JobStatus`, `SourceFile`, `ImportSource`, `IacFormat` value objects; ORM rows + mappers — **implemented** |
| Tables | `terraform.{import_jobs, export_jobs, file_ownership}`; `uq_import_jobs_org_id_idempotency_key` exists → **no migration** |
| Stubs to fill | `application/{importer,sanitizer,services,exporter,queries}.py`, `infrastructure/repositories.py`, `ports/{inbound,outbound}.py`, `workflows/{workflows,activities}.py`, `api/{router,schemas}.py` |
| Proposal path | `WarehousePort.propose` + `ProposalDraft(source="terraform-import")` → `origin=import` → **authority `terraform`** already wired in P2 |
| Versions/WS | Version per apply and `graph.patched` over the socket are live (P3), so "accept → version 2" and progress events need no new plumbing |
| Upload | `python-multipart` 0.0.34 installed (multipart works) |
| Temporal | Server + worker running; `ModuleSpec.workflows/activities` are collected from every module — registering is two lines |
| Fixture tooling | `terraform` **v1.17.1** installed; the pinned **hashicorp/aws 6.36.0** provider is already in `~/.terraform.d/plugin-cache`, so `init` works offline |
| Gaps found | **no `generic` catalog kind** (18 kinds only); **no `owned_by_id` on `component.add`**, so companions cannot be folded; **`app/core/storage/s3.py` is a 1-line stub**; `localstack` sits behind the `aws` compose profile |

## Decisions

Everything not listed follows the module README and the ticket. These are the points where the
ticket, the contract and the code disagree, or where the plan has to choose.

| # | Decision | Why |
| --- | --- | --- |
| **P4-1** | **Always propose, never apply.** Drop the ticket's "apply directly when the graph is empty". | 08 §"Proposals" says imports *always* produce a proposal, and `WarehousePort` has `propose` only (no submit). The empty-graph case is one accept. |
| **P4-2** | A **`generic` kind** is added to the catalog (synthetic: free-form schema, neutral icon, `role: helper`). | The warehouse validates every component's kind against the catalog, so "unknown type → `generic`" is impossible without it. Ripple: the 18-kind assertions become 19. |
| **P4-3** | **Resolve references through `configuration`, not ids.** Parents and edges come from `configuration…expressions.<attr>.references` (address → address), with literal `after` values as the fallback. | A pre-apply plan has `after.*.id = null`; address-based resolution is what actually works on a credential-free plan and on a re-import alike. |
| **P4-4** | **Companions need a warehouse change first**: `owned_by_id` is added to `component.add` (domain, pipeline, API schema) and validated against the owner kind's catalog `companions`. | The ticket asks the importer to fold companions into owners; P2's op has no such field, and inventing a second write path is worse. |
| **P4-5** | **S3 is optional.** `app/core/storage/s3.py` becomes a real client; if it is not configured, `plan_uri` stays `null` and the sanitized plan is parsed in memory. | The demo must not depend on a localstack profile, and the exit gate does not read `plan_uri`. Enabling `--profile aws` switches storage on with no code change. |
| **P4-6** | **One runner, two callers.** The whole job is one activity `run_import(job_id)`; the API starts the Temporal workflow when the client is connected, otherwise an in-process task runs the same function. | Tests and `make dev` have no Temporal client attached to the API; production keeps the durable path. The activity is identical either way. |
| **P4-7** | The fixture lives in **`octopoda-backend/examples/orders-infra/`**, not in the outer checkout. | The backend is its own git repo and its tests must run from a clean clone. |
| **P4-8** | `total` counts `resource_changes` whose actions are not `no-op`/`delete`; `supported` = mapped to a catalog kind, `generic` = mapped to `generic`. | A plan file lists unchanged resources too; counting them would deflate coverage for no reason. |
| **P4-9** | `source_refs = [{type: "terraform", address, module?}]`; `file`/`line` stay `null`. | `plan.json` carries addresses, not source positions — the positions live in a sanitized plan's `configuration`, not per resource. Honest beats invented. |
| **P4-10** | The upload is **validated before the job exists** (`format_version`, non-empty `resource_changes`) → `422`. | A malformed file must not leave a queued job that can only fail. |
| **P4-11** | Progress is one `job.progress` outbox row per step (`sanitize` 20 → `map` 60 → `propose` 90 → `done` 100), published on the architecture channel. | The relay and the WS gateway already exist; the import UI just listens. |
| **P4-12** | Importing into a graph that already has `user`-authority paths yields a **conflicted** proposal (409 on submit is impossible — it is a proposal). | P2's authority rules apply unchanged; P4's demo path imports into a fresh architecture, and the conflict UI is P5/FE work. |

## Scope of this build

**In:** `examples/orders-infra` fixture + committed `plan.json`, sanitizer, mapping (kinds, parents,
edges, companions, generic, coverage, source refs), import job + repository, upload/read API,
Temporal activity/workflow with the in-process fallback, optional S3 artifact, `job.progress`
events, docs + OpenAPI + generated client.

**Out (with owner):**

| Deferred | Why / owner |
| --- | --- |
| HCL export (`exporter.py`, `ExportJob`) | P5 (the plan moved T1 there) |
| Git / PR sync, `file_ownership`, `ImportSource.CI` | P6; the columns exist |
| Re-import diffing against a previous version, `generic` → real kind promotion | P6; needs versions in the UI |
| Import into a graph with user-authority conflicts (resolution UX) | P5/FE-06 |
| Raw `plan.json` retention in S3 as evidence | P5 (needs the same storage client) |

## Work packages

Eight packages, **≈16.5 h** against the 13 h ticket estimate — the delta is the two cross-module
prerequisites (P4-2, P4-4) that the ticket assumed away, plus the API/codegen tail.

### W1 — `generic` catalog kind (1.5 h) · P4-2

- `app/modules/catalog/definitions/aws/generic.yaml`: `canonicalKind: generic`, `placement.container: false`,
  `allowedParents: []`, `schema.defaults: {}`, free-form JSON Schema
  (`{type: object, additionalProperties: true}`), a neutral existing icon key, minimal `ui` hints.
- The loader rejects a definition with no generated snapshot (`catalog_set.py`: "no generated
  attributes for kinds"), so either ship a minimal `catalog/aws/6.36.0/generic.attributes.json` or
  teach the loader a `synthetic: true` flag. Prefer the flag: one code path, no fake provider data.
- Update the tests that assert **18** kinds (`test_catalog_kinds_api`, `test_catalog_definitions`,
  icons) to 19 and add the new kind to any expected list.
- **Done when:** `make catalog-check && make seed-catalog` green, `GET /v1/catalog/kinds` = 19.

### W2 — `examples/orders-infra` fixture (3 h) · **M-INT-02**

- `examples/orders-infra/*.tf` + `versions.tf` pinning `hashicorp/aws 6.36.0`; provider config with
  `skip_credentials_validation`, `skip_requesting_account_id`, `skip_metadata_api_check`,
  `access_key`/`secret_key` set to dummy values.
- Resources: VPC, 2 public + 2 private subnets, 2 SGs (+ rules), ALB → target group → listener →
  Lambda (`orders`), `aws_lambda_permission`, RDS Postgres (`orders-db`, multi-AZ) with subnet group
  and parameter group, S3 `invoices` with a bucket policy, SQS `orders-queue` + DLQ, one IAM role,
  one log group, and `aws_cloudwatch_dashboard` (the unsupported kind).
- `terraform init -plugin-dir ~/.terraform.d/plugin-cache` (the cache already holds
  `registry.terraform.io/hashicorp/aws/6.36.0/darwin_arm64`, so init works offline), then
  `terraform plan -refresh=false -out=tfplan` + `terraform show -json tfplan > plan.json`.
  Commit `plan.json`; `.gitignore` the state and the binary plan.
- **Done when:** `plan.json` parses, contains `format_version`, `resource_changes` (≈18 entries) and
  `configuration`, and `after.*.id` is `null` for new resources (which is what makes P4-3 real).

### W3 — Warehouse: `owned_by_id` on `component.add` (1.5 h) · P4-4

- `domain/value_objects.ComponentDraft`: `owned_by_id: UUID | str | None`.
- `domain/change_set/pipeline`: resolve it like `parent_id` (temp id or real id) and set
  `Component.owned_by_id`; the semantic document already includes `ownedById`.
- `domain/change_set/validators`: if `owned_by_id` is set, the **owner's** kind must list this kind in
  its catalog `companions` → else `OCTO_WH_400_INVALID_PARENT` with the owner's handle.
- `api/schemas.ComponentDraftIn`: accept `ownedById` (public id or temp id).
- **Done when:** the five-op demo still applies, and a new warehouse test proves a role folded under
  a Lambda is linked by `owned_by_id` and rejected when the catalog does not declare the companion.

### W4 — Sanitizer (1 h)

- `application/sanitizer.py`, pure: `sanitize(plan: dict) -> tuple[dict, int]`.
- Redact `sensitive_values` and any value under a secret-ish key (`secret|password|token|api_?key|
  credential|private_key`), and every 12-digit account id inside an ARN (`arn:aws:…:123456789012:…`),
  replacing with `"***"`; count replacements.
- **Done when:** unit tests prove a nested secret, a policy document with an account id, and a
  Lambda env-var password are all redacted, and that the original is not mutated.

### W5 — Mapping (4 h) · P4-3, P4-8, P4-9

- `application/importer.py`, pure: `build_import(plan, known_kinds) -> ImportPlan {ops, coverage,
  unmapped, source_refs}`; no I/O, no database.
- Address index from `resource_changes` (`address`, `module_address`, `type`, `name`,
  `change.after`, `change.after_unknown`, `configuration` expressions).
- Kind mapping: `type` in catalog → itself; else `generic` with raw `after` in `extensions`, plus an
  `unmapped` entry (`{address, type, reason}`).
- Handles: slugified `type_name` (`aws_lambda_function.orders` → `orders`, prefixed by the type's
  short name when it would collide: `lambda_orders`), unique within the import.
- Parents: `_PARENT_ATTRIBUTES` (child attr → parent kind): `vpc_id`→`aws_vpc`,
  `subnet_id`→`aws_subnet`, `subnet_ids`/`vpc_config.subnet_ids`→n×`aws_subnet`,
  `db_subnet_group_name`→`aws_db_subnet_group`, `load_balancer_arn`→`aws_lb`,
  `security_group_id`→`aws_security_group`, `route_table_id`→`aws_route_table`.
- Edges: Lambda env var / IAM statement referencing another address → `reads_from`/`writes_to`/
  `reads_writes` by target kind; `aws_lambda_event_source_mapping` → queue `triggers` lambda;
  ALB listener + target group → ALB `routes_to` lambda; SG rule → `secured_by`; IAM role attachment →
  `uses_identity`. Intents are the ones the catalog declares for the pair (P4 validates against the
  same rules the warehouse enforces, so an unsupported pair is dropped and counted).
- Companions: a resource whose kind is in the **owner's** `companions` and whose address is
  referenced by the owner (`role`, `log group`, `target group`, `listener`, `db subnet group`,
  `db parameter group`, `route table`) is emitted with `ownedById`, not as a top-level node.
- `coverage = {supported, generic, total}`, `unmapped` sorted by address.
- **Done when:** unit tests cover a VPC→subnet→lambda chain resolved through `configuration`
  references with `id = null`, the dashboard as `generic`, a companion folded, and coverage math.

### W6 — Job service, repository and API (2.5 h) · P4-6, P4-10

- `infrastructure/repositories.ImportJobRepository`: `insert`, `get`, `get_by_key(org, key)`,
  `update`, `find(project, after, limit)`.
- `application/services.ImportService`:
  - `create(actor, project, *, architecture, filename, payload, idempotency_key)` — authz
    (`arch:write`, project visible), parse/validate JSON, replay by key, insert `queued`, enqueue;
  - `get(actor, job)` — read policy + project visibility;
  - `enqueue(job)` — Temporal `start_workflow` if connected, else `asyncio.create_task` on the
    in-process runner.
- `api/router.py`: `POST /v1/projects/{project}/imports` (multipart `file`, form `architecture`,
  `Idempotency-Key` header), `GET /v1/imports/{import}`; `api/schemas.py` `ImportJobOut`
  (`id, status, coverage, unmapped, architectureId, changeSetId, proposalId?, error, timestamps`).
- `app/api/deps.py`: `get_import_service`, `ImportServiceDep`, `ResolvedImport` +
  `get_import_context` (decode `imp_` → load → resolve org via identity → 404 `OCTO_TF_404_NOT_FOUND`).
- `IdPrefix`: reuse `IdPrefix.JOB` (`job_…`) or add `IMPORT = "imp"`; prefer adding one.
- **Done when:** AC1, AC5 and the cross-tenant/malformed-payload cases pass.

### W7 — Activity, workflow, storage and progress (2 h) · P4-5, P4-6, P4-11

- `app/core/storage/s3.py`: `boto3` client from settings (`S3_ENDPOINT_URL`, `S3_BUCKET`), `enabled`
  property, `put_json(key, payload)`, `get_json(key)`; mirrors `r2.py`'s construction.
- `workflows/activities.run_import(job_id)`: own session → load job → `running` + `job.progress(20)`
  → sanitize → optional `put_json("imports/{job}/{plan}.json")` → `known kinds` via `CatalogPort` →
  `build_import` → `job.progress(60)` → `WarehousePort.propose(source="terraform-import")` →
  `job.progress(90)` → store `coverage`, `unmapped`, `redaction_count`, `change_set_id`, `plan_uri`,
  `succeeded` + `job.progress(100)`; any exception → `failed` with `{code,message}`.
- `workflows/workflows.ImportPlanWorkflow`: one activity with an explicit retry policy
  (`maximum_attempts=3`, backoff) and a 5-minute timeout.
- `module.py`: register the workflow and the activity.
- **Done when:** AC2/AC4 pass through the in-process runner, and the activity is exercised directly
  in a test with a fake warehouse port.

### W8 — Docs, OpenAPI, frontend (1 h)

- `terraform/README.md` status + API table; `catalog` README (the `generic` kind);
  `warehouse/README.md` (the `ownedById` field); backend README "API today" + `/docs/running.md`
  (upload + poll + accept curl, offline plan generation); execution-plan P4 boxes;
  `docs/backlog/mohamed-tasks.md` ticks.
- `make openapi` → `OPENAPI_URL=../octopoda-backend/openapi.json pnpm gen:api` → `pnpm typecheck`.

## API

| Method | Path | Who | Success |
| --- | --- | --- | --- |
| `POST` | `/v1/projects/{project}/imports` | engineer / `arch:write` | `202 ImportJobOut` (`Idempotency-Key` required; multipart `file` + `architecture`) |
| `GET` | `/v1/imports/{import}` | viewer / `arch:read` | `200 ImportJobOut` (status, coverage, unmapped, changeSetId) |

Errors: `422 OCTO_TF_422_PLAN` (not a plan / missing `resource_changes`), `404 OCTO_TF_404_NOT_FOUND`
(project/architecture not visible), `409 OCTO_TF_409_IDEMPOTENCY_MISMATCH` (same key, different
bytes), `403 OCTO_TF_403_FORBIDDEN`.

## Pipeline (one job, one activity)

```
1 parse+validate   upload → format_version, resource_changes           → 422 before any row
2 replay           get_by_key(org, key)                                → 202 same job
3 insert           import_jobs(status=queued, idempotency_key, …)      → commit, then enqueue
4 sanitize         sensitive_values / secrets / 12-digit account ids   → redaction_count
5 store            S3 put_json when configured, else plan_uri=None
6 kinds            CatalogPort.get_kind per distinct type (cached)
7 map              addresses → handles → parents → edges → companions → coverage + unmapped
8 propose          WarehousePort.propose(origin=import, base=head)     → proposal + change_set
9 finish           coverage/unmapped/change_set_id/plan_uri, status=succeeded
```

Every step writes a `job.progress` outbox row; the proposal itself emits `proposal.created` and the
accept emits `graph.patched` — the UI needs no new event type.

## Tests (≈25 new)

**Unit** — sanitizer (secret key, ARN account id, nested policy, non-mutation, count) · mapping
(reference-based parent with `id: null`, `subnet_ids` list → n parents, nested
`vpc_config.subnet_ids`, edge intents per catalog pair, unknown → `generic` + `extensions` +
`unmapped`, companion folded into `ownedById`, handle collision, coverage math) · job service
(replay by key, mismatch → 409, malformed plan → 422).

**Integration** (`tests/integration/test_terraform_import.py`, self-purging `p4-%` orgs) — the
`orders-infra` fixture: `202` → poll → `succeeded`, coverage ≥ 90 %, dashboard unmapped; the
proposal diff has ~15–20 added components; accept → version 2; the same key twice → one job;
`GET /imports/{id}` cross-tenant → 404; a secret scan over `import_jobs`/`proposals`/`change_sets`/
`revisions` finds nothing; the `job.progress` rows exist in `core.outbox_events`.

## Verification

```bash
cd octopoda-backend && make lint && make test            # 445 → ~470
make catalog-check && make seed-catalog                  # 19 kinds
make openapi && cd ../octopoda-front && OPENAPI_URL=../octopoda-backend/openapi.json pnpm gen:api && pnpm typecheck

# the exit gate
curl -s -X POST "localhost:8000/v1/projects/$PRJ/imports" -H "Authorization: Bearer $TOKEN" \
  -H "Idempotency-Key: $(uuidgen)" -F "architecture=$ARC" -F "file=@examples/orders-infra/plan.json"
curl -s "localhost:8000/v1/imports/$IMP" -H "Authorization: Bearer $TOKEN" | jq '{status, coverage, unmapped}'
curl -s -X POST "localhost:8000/v1/proposals/$PRP/accept" -H "Authorization: Bearer $TOKEN" | jq '{revision}'
curl -s "localhost:8000/v1/architectures/$ARC/versions" -H "Authorization: Bearer $TOKEN" | jq '.data[0].seq'
```

## Hand-off

- **P5 evidence/exporter:** reads `versions` + `WarehousePort.get_graph`/`load_revisions`; the S3
  client built here is what stores plan/scan/bundle artifacts.
- **P6 git sync:** `file_ownership` and `ImportSource.CI` are already modelled; a CI import is the
  same activity with `source=ci` and a commit sha.
- **Catalog:** the `generic` kind is the escape hatch I10 needs; a later promotion flow can turn a
  `generic` component into a real kind through a normal change set.

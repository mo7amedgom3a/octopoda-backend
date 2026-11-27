# Tests

> **Status:** the suite covers data-layer/mapping/DB-rule checks, health, module registration and
> import contracts. The wider domain/contract/golden-repo/security/performance pyramid grows as
> modules gain behaviour.

Tests live here, not beside the modules. One pytest suite, one configuration in
[`../pyproject.toml`](../pyproject.toml).

## Layout

```
tests/
├── conftest.py                 # shared fixtures (app without lifespan)
├── unit/
│   ├── test_health.py          # /health, module registry, prefixed IDs
│   └── ...                     # pure domain/application tests
├── architecture/
│   ├── test_import_rules.py    # runs `lint-imports` and fails on boundary violations
│   └── test_db_rules.py        # schema has PKs/indexes only; no FKs/checks/triggers
├── contract/                   # ports, adapters, MCP tools, manifests (planned)
└── integration/
    └── test_data_layer.py      # 73 tables / 13 schemas, entity/row mapping
```

## Current tests

| Test | What it protects |
| --- | --- |
| `test_health_returns_ok` | `/health` liveness shape |
| `test_every_module_is_registered` | All 15 `ModuleSpec`s load in `MODULE_NAMES` order |
| `test_prefixed_ids` | ID prefixes (`cmp_…`) |
| `test_import_contracts_hold` | Module independence, layering, domain purity, shared-kernel direction |
| `test_db_rules` | PK/index-only schema, no FKs/checks/triggers/functions/defaults |
| `test_data_layer` | 73 tables/13 schemas, mapping/entity/row alignment |

The suite is infra-free by design: [`conftest.py`](conftest.py) creates the app with
`Settings(environment="test")` and **does not run the lifespan**, so no Postgres/Redis/Temporal
is needed. This keeps unit tests fast and deterministic.

## Running

```bash
uv run pytest                       # all tests
uv run pytest tests/unit -q         # unit only
uv run pytest -k change_set         # by name
uv run pytest --cov=app --cov-report=term-missing
uv run lint-imports                 # architecture contracts directly
```

Docker equivalent:

```bash
docker compose run --rm api pytest
```

The architecture test skips if `lint-imports` is not installed (it is installed by `uv sync`).

## Test pyramid

| Layer | Goal | Speed | Infrastructure |
| --- | --- | --- | --- |
| Domain unit | Invariants, value objects, state transitions | ms | none |
| Application unit | Use-case orchestration, errors, idempotency | ms | fake ports |
| API | Status codes, schemas, auth, error envelope, tenant scope | ms–s | app, no DB |
| Contract | Inbound/outbound ports, adapter manifests, MCP tools | ms | fakes |
| Integration | Repositories, transactions, migrations, RLS/tenancy | seconds | Postgres (and Redis/Temporal when needed) |
| Golden repos | Importer/exporter fidelity, unknown handling | minutes | fixtures + sandbox/CI |
| Security | Tenant isolation, secret scanning, HMAC, sanitization | mixed | targeted |
| Performance | DSL→diagram, apply p95, 150-component canvas, import time | slow | load fixtures |

Prefer many small tests at the top and few broad end-to-end tests at the bottom. Every bug fix
gets a regression test.

## Conventions

- Test files: `test_<behaviour>.py`; test names describe the rule, not the method:
  `test_stale_base_revision_is_rejected_with_conflicting_paths`.
- Use `pytest.mark.asyncio` or `asyncio_mode = "auto"` (already configured).
- Build domain objects with factory helpers; avoid duplicating 20 lines of setup.
- Fake **ports**, not domain objects. A fake repository is a small in-memory implementation of
  the Protocol.
- No network, no real cloud, no arbitrary sleeps. Freeze time/IDs when needed.
- Assert stable error codes and paths, not just status codes.
- One logical assertion per test where practical; table-driven for role/action matrices.
- Do not weaken `mypy`/Ruff to pass a test; use a narrow `# noqa` with a reason.
- Keep fixtures scoped; no shared mutable state across tests.

## Planned additions per module

| Area | Tests to add |
| --- | --- |
| Warehouse | Atomicity, idempotency, stale revision, authority conflicts, provenance, snapshots |
| Catalog | Definition loading, config/parent/edge validation, companion expansion |
| DSL | Property-based round-trip, golden files, diagnostics positions |
| Terraform | Golden repo import, unknown→generic, sanitizer, deterministic HCL, `moved` blocks |
| Evidence | Normalizer goldens, target mapping, idempotency, append-only, cost math |
| Versions | Immutability, monotonic numbering, hash stability, diff, restore proposal |
| Sync | Health thresholds, webhook HMAC/replay, quarantine/replay, coverage |
| Git | Webhook dedupe, PR comment idempotency, no-main-push, tenant isolation |
| Agents/MCP | Tool schemas/scopes, no apply tool, budget/repair loop, prompt injection |
| Identity | Role/action matrix, token hashing/expiry, cross-tenant 404 |
| Audit | Append-only enforcement, redaction, retention/purge, fail-closed |

## Integration tests

Guidelines:

- Use a real Postgres with the same major version as Compose (17).
- Apply migrations to a clean database, not `create_all`.
- Wrap each test in a transaction and roll back, or use a dedicated schema/database.
- Test tenant isolation by querying with a different `org_id`; expect 404/empty, not 403 leaks.
- For Temporal, use the time-skipping test environment and fake activities where possible; use
  Compose for true worker smoke tests.
- For S3, use LocalStack (`--profile aws`) or a fake object-store port; never AWS.
- Mark slow tests (`@pytest.mark.integration`/`slow`) and document how CI starts dependencies.

Do not make the default `uv run pytest` require Docker. Keep it fast; run integration in a
separate job/target.

## Contract tests

For every inbound/outbound port, adapter and MCP tool:

- The facade/port exists and its DTOs are stable.
- A consumer adapter calls only the provider inbound port.
- Adapter manifests have required fields, a valid direction/write mode, and a component-matrix
  row.
- MCP tools have a schema, scope, handler and audit path; **no apply tool exists**.
- Golden payloads: import reports, scanner outputs, webhook bodies, change sets.
- Idempotency/replay: duplicate keys produce one result.
- Schema compatibility: current + one previous minor version.

## Security and isolation tests

Required before beta:

- Cross-tenant reads/writes return 404 for every role and resource.
- No cloud credential fields/SDK calls in control-plane code (static check).
- Sandbox has no cloud credentials and restricted egress (IMDS/private ranges blocked).
- `plan.json` secrets/account IDs are redacted before storage/LLM (fixture).
- Webhook HMAC/timestamp/replay rejection.
- Token hashing, one-time display, expiry/revocation.
- No secrets in logs/fixtures; dependency/container scan in CI.

## Performance and golden repos

From the product test plan:

- 25 golden AWS Terraform repos, pinned commits, expected component/edge counts, known unknowns.
- Import ≤5 min for a 100-resource repo; model run ≤60 s.
- Change-set apply p95 ≤500 ms at 100 concurrent users.
- DSL→diagram ≤500 ms for 150 components; 60 fps canvas (frontend).
- Git push → version p95 ≤2 min.

Keep fixtures small in the repo; fetch or generate large repos in CI with a pinned cache.

## CI gates

Fail the build on:

- a broken architecture contract (`lint-imports`),
- a change set that loses data or applies partially,
- a generated HCL that does not `fmt`/`validate`,
- a cross-tenant test failure,
- a secret in a fixture/log,
- an adapter/tool contract regression.

## Debugging

```bash
uv run pytest -x -vv                 # stop at first failure, verbose
uv run pytest --lf                   # last failed
uv run pytest --pdb                   # drop into debugger
uv run pytest -k test_name --log-cli-level=DEBUG
```

If a test needs infrastructure, start only what it needs:

```bash
docker compose up -d postgres redis temporal temporal-namespace
```

## Related

- [Backend overview](../README.md)
- [Contributing §8](../docs/contributing.md#8-testing-requirements)
- [Running](../docs/running.md)
- [Product test plan](../../docs/product_context/07-mvp-plan.md#11-test-plan)

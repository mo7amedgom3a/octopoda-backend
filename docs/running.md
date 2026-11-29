# Running the backend

> **Status:** the Docker stack and health checks work, and the P1–P3 spine is live — identity,
> catalog, projects, warehouse (change sets, graph reads, proposals), versions, layout, view models
> and the realtime relay. Migrations `0001` (pgvector) and `0002` (73 tables in 13 module schemas)
> are applied by the `migrate` service.

This is the practical runbook. For design context read [`architecture.md`](architecture.md);
for the backend overview read [`../README.md`](../README.md).

## 1. Prerequisites

| Tool | Version | Why |
| --- | --- | --- |
| Docker Engine | 24+ | Container runtime |
| Docker Compose | **2.24+** | `docker-compose.prod.yml` uses `!reset` |
| `uv` | 0.12+ | Host-side Python environment (optional if you only use containers) |
| Python | **3.13.x** | Pinned in `.python-version`; `uv` can install it |
| `make` | any | Optional convenience targets |
| `curl` | any | Health checks |
| AWS CLI | optional | Only for LocalStack/S3 experiments |

```bash
docker --version
docker compose version     # must be >= 2.24
uv --version
```

## 2. What Compose starts

```
                     ┌──────────────┐
     :8000 ─────────▶│     api      │──────┐
                     └──────────────┘      │
                     ┌──────────────┐      ├──▶ postgres:5432
                     │    worker    │──────┤    redis:6379
                     └──────────────┘      │    temporal:7233
                     ┌──────────────┐      │    localstack:4566 (optional)
     :8080 ─────────▶│ temporal-ui  │──────┘
                     └──────────────┘
```

| Service | Image | Role |
| --- | --- | --- |
| `postgres` | `pgvector/pgvector:0.8.7-pg17-trixie` | App DB (pgvector) + Temporal DBs |
| `redis` | `redis:8.8.4-alpine` | Cache/pub-sub |
| `temporal-schema` | `temporalio/admin-tools` | Creates/updates Temporal schemas (one-shot) |
| `temporal` | `temporalio/server:1.32.2` | Workflow server |
| `temporal-namespace` | `temporalio/admin-tools` | Creates `default` namespace (one-shot) |
| `temporal-ui` | `temporalio/ui:2.58.1` | UI on `:8080` |
| `migrate` | backend `dev` target | `alembic upgrade head` (one-shot) |
| `api` | backend `dev` target | Uvicorn with reload on `:8000` |
| `worker` | backend `dev` target | `watchfiles` + `python -m app.worker.main` |
| `localstack` | `localstack/localstack:2026.11.1` | S3 emulation, profile `aws` only |

The `api` service waits for Postgres, Redis, a successful `migrate` and the Temporal
namespace. The `worker` waits for the same dependencies, so start the whole stack rather than
only `api` on a cold machine.

## 3. First run

```bash
cd octopoda-backend
cp .env.example .env
docker compose up -d --build
docker compose ps
```

What happens:

1. Postgres starts and runs `docker/postgres/init/01-create-dbs.sql` **only if the data volume
   is empty**. It enables the `vector` extension and creates the `temporal` and
   `temporal_visibility` databases. The application database (`octopoda`) is created by the
   Postgres image.
2. `temporal-schema` creates/upgrades the Temporal schemas.
3. `temporal` starts and `temporal-namespace` registers `default` (idempotent, 72 h retention).
4. `migrate` runs `alembic upgrade head`. Today it applies the baseline
   `0001_enable_pgvector` migration; application tables are still pending.
5. `api` and `worker` start with bind-mounted `./app` and `./migrations`.

Wait for health:

```bash
docker compose ps
curl -s http://localhost:8000/health
curl -s http://localhost:8000/ready | python -m json.tool
```

`/ready` returns `200` only when Postgres, Redis and Temporal are all reachable. If it returns
`503`, read the `checks` object: each dependency reports `ok` or an error class.

### Open

| URL | What |
| --- | --- |
| <http://localhost:8000/docs> | Swagger UI |
| <http://localhost:8000/openapi.json> | OpenAPI schema |
| <http://localhost:8000/health> | Liveness |
| <http://localhost:8000/ready> | Dependency readiness |
| <http://localhost:8080> | Temporal UI (namespace `default`) |

## 4. Day-to-day commands

```bash
docker compose ps                       # service status, one-shot exits included
docker compose logs -f api worker       # application logs
docker compose logs -f migrate          # migration output
docker compose exec api bash            # shell in the API container
docker compose exec postgres psql -U octopoda -d octopoda
docker compose stop                     # stop without removing
docker compose down                     # stop and remove containers, keep volumes
docker compose down -v                  # stop and delete volumes (all local data)
docker compose build api                # rebuild after Dockerfile/dependency changes
```

### Make targets

| Target | Command | Use |
| --- | --- | --- |
| `make help` | — | List targets |
| `make install` | `uv sync` | Host deps |
| `make up` | `docker compose up -d --build` | Start the stack |
| `make down` | `docker compose down` | Stop, keep volumes |
| `make logs` | `docker compose logs -f api worker` | Follow app logs |
| `make ps` | `docker compose ps -a` | Status |
| `make migrate` | `docker compose run --rm migrate` | Apply migrations |
| `make revision m="..."` | `docker compose run --rm migrate alembic revision --autogenerate -m "..."` | Generate a revision |
| `make shell` | `docker compose exec api bash` | API shell |
| `make lint` | Ruff + format check + mypy + import contracts | CI-equivalent |
| `make format` | Ruff format + autofix | Local formatting |
| `make test` | `uv run pytest` | Tests |
| `make openapi` | Export `openapi.json` | Frontend codegen |
| `make image` | Build the production runtime image | Release check |

## 5. Host development (API/worker outside Docker)

Use containers only for infrastructure.

```bash
cd octopoda-backend
uv sync
cp .env.example .env                       # if you do not have one

docker compose up -d postgres redis temporal temporal-namespace
uv run alembic upgrade head

# terminal 1 — API, hot reload
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

# terminal 2 — Temporal worker
uv run python -m app.worker.main
```

Notes:

- `.env.example` targets `localhost`, which is correct for host processes. Compose overrides
  hostnames inside containers.
- `temporal-namespace` is one-shot; `docker compose ps -a` shows it as exited. That is normal.
- If you change `pyproject.toml` or `uv.lock`, run `uv sync` again.
- Python 3.13 is required. If `uv` cannot find it: `uv python install 3.13`.
- The worker is a plain process; stop it with `Ctrl+C`. It reconnects on restart.

### Running only Postgres/Redis

```bash
docker compose up -d postgres redis
# host API needs Temporal too; start it when you test workflows:
docker compose up -d temporal temporal-namespace
```

## 6. Environment configuration

All settings are read by `app/core/config.py` from the process environment or `.env`.
The canonical list is [`.env.example`](../.env.example).

| Variable | Compose value | Host value | Notes |
| --- | --- | --- | --- |
| `ENVIRONMENT` | `local` | `local` | `local`, `test`, `staging`, `production` |
| `DEBUG` | `false` | `false` | Do not enable in production |
| `LOG_LEVEL` | `INFO` | `INFO` | `DEBUG` for troubleshooting |
| `LOG_JSON` | `false` | `false` | Set `true` in deployed environments |
| `API_PREFIX` | `/v1` | `/v1` | Module routers mount here |
| `CORS_ORIGINS` | from `.env` | `http://localhost:5173` | JSON list; add your frontend origin |
| `AUTH_JWT_SECRET` | from `.env` | from `.env` | **Required outside local/test**; the app refuses to boot in staging/production without it |
| `AUTH_JWT_TTL_MINUTES` | `60` | `60` | Dev access-token lifetime |
| `AUTH_JWT_ISSUER` / `AUDIENCE` | `octopoda` / `octopoda-api` | same | Verified on every request |
| `DATABASE_URL` | `postgresql+asyncpg://...@postgres:5432/...` | `...@localhost:5432/...` | Compose overrides hostname |
| `REDIS_URL` | `redis://redis:6379/0` | `redis://localhost:6379/0` | |
| `TEMPORAL_HOST` | `temporal:7233` | `localhost:7233` | |
| `TEMPORAL_NAMESPACE` | `default` | `default` | Must exist |
| `TEMPORAL_TASK_QUEUE` | `octopoda-main` | `octopoda-main` | API and worker must match |
| `S3_ENDPOINT_URL` | `http://localstack:4566` | `http://localhost:4566` | Only used with LocalStack |
| `S3_BUCKET` | `octopoda-artifacts` | same | Create it in LocalStack/AWS yourself |
| `AWS_REGION` | `me-central-1` | same | Not a credential |
| `OPENAI_API_KEY` | unset | unset | Agent features are not wired yet |

**Never put real cloud credentials in this stack.** The backend intentionally has no field for
AWS/GCP/Azure keys. Plans and export bundles go to **Cloudflare R2** when its credentials are set
(`R2_ARTIFACTS_BUCKET`, or the assets bucket when unset), then to S3/LocalStack
(`AWS_REGION`, `S3_ENDPOINT_URL`, `S3_BUCKET`), then to `ARTIFACTS_DIR` on disk,
not cloud access.

### Signing in locally

`POST /v1/auth/dev-token` is available only when `ENVIRONMENT` is `local` or `test`. It bootstraps
org `acme`, a user and an owner membership on first call (idempotent), then returns an HS256 token:

```bash
RESP=$(curl -s -X POST localhost:8000/v1/auth/dev-token -H 'Content-Type: application/json' -d '{}')
TOKEN=$(echo "$RESP" | jq -r .accessToken)
ORG=$(echo "$RESP" | jq -r .organization.id)

curl -s localhost:8000/v1/me -H "Authorization: Bearer $TOKEN" | jq
curl -s localhost:8000/v1/orgs/acme -H "Authorization: Bearer $TOKEN" | jq   # slug or org_… id

# an API token for CI/MCP (secret is shown once)
curl -s -X POST "localhost:8000/v1/orgs/$ORG/tokens" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"name":"github-actions","kind":"ci"}' | jq '{tokenPrefix, secret}'

# a project and an architecture (defaults: aws / me-central-1 / prod)
PRJ=$(curl -s -X POST "localhost:8000/v1/orgs/$ORG/projects" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"name":"Orders platform"}' | jq -r .id)
ARC=$(curl -s -X POST "localhost:8000/v1/projects/$PRJ/architectures" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"name":"orders-api"}' | jq -r .id)

curl -s "localhost:8000/v1/orgs/$ORG/projects" -H "Authorization: Bearer $TOKEN" | jq '.data[].slug'
curl -s "localhost:8000/v1/architectures/$ARC" -H "Authorization: Bearer $TOKEN" \
  | jq '{provider, region, environment}'

# archive and restore are a PATCH, never a DELETE
curl -s -X PATCH "localhost:8000/v1/projects/$PRJ" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"archived":true}' | jq .archivedAt
```

Every route accepts `Authorization: Bearer <jwt>` or `Authorization: Bearer oct_…` (an API token).
A tenant the credential cannot see returns **404**, not 403.

### The graph: one change set per action

The warehouse is the only writer of graph state. Every authoring path (canvas, DSL, import, agent)
submits the same typed change set; it applies atomically at a known `baseRevision`, and the
`Idempotency-Key` makes a retry a replay instead of a second apply.

```bash
# 5 ops: vpc -> subnet -> lambda, a root bucket, one edge. attribute names are Terraform's.
curl -s -X POST "localhost:8000/v1/architectures/$ARC/change-sets" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -H "Idempotency-Key: $(uuidgen)" \
  -d '{"baseRevision":0,"source":{"component":"dsl"},"ops":[
        {"op":"component.add","component":{"tempId":"vpc","handle":"orders-vpc","kind":"aws_vpc",
          "overrides":{"cidr_block":"10.0.0.0/16"}}},
        {"op":"component.add","component":{"tempId":"subnet","handle":"orders-private-a",
          "kind":"aws_subnet","parentId":"vpc",
          "overrides":{"cidr_block":"10.0.1.0/24","availability_zone":"me-central-1a"}}},
        {"op":"component.add","component":{"tempId":"api","handle":"orders-api",
          "kind":"aws_lambda_function","parentId":"subnet"}},
        {"op":"component.add","component":{"tempId":"bucket","handle":"invoices","kind":"aws_s3_bucket"}},
        {"op":"edge.add","edge":{"tempId":"e1","fromId":"api","toId":"bucket","intent":"writes_to"}}]}' \
  | jq '{revision, status: .changeSet.status, idMap}'

curl -s "localhost:8000/v1/architectures/$ARC/graph" -H "Authorization: Bearer $TOKEN" \
  | jq '{revision, components: [.components[].handle], connections: (.connections | length)}'

# inspect what is wrong before submitting: nothing is persisted
curl -s -X POST "localhost:8000/v1/architectures/$ARC/change-sets/validate" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"baseRevision":0,"source":{"component":"canvas"},"ops":[
        {"op":"component.update","targetId":"cmp_…","path":"/overrides/multi_az","value":true}]}' \
  | jq '{ok, currentRevision, issues: [.issues[] | {code, path, blocking}]}'
```

A rejected change set is **stored**: the 400 body carries `details.issues` and `details.changeSetId`,
and replaying the same key returns the same 400. `source.component` must be one of
`dsl`, `canvas`, `agent`, `mcp`, `cli` — `import` is server-derived and only the importer may claim it.

### History, layout, the canvas document and realtime

Every applied change set freezes a **version**; the graph can be rebuilt from its manifest at any
time, compared, or restored as a proposal.

```bash
# history (newest first) and one version's graph
curl -s "localhost:8000/v1/architectures/$ARC/versions" -H "Authorization: Bearer $TOKEN" | jq '.data[] | {seq, label, graphRevision}'
VER=$(curl -s "localhost:8000/v1/architectures/$ARC/versions" -H "Authorization: Bearer $TOKEN" | jq -r '.data[0].id')
curl -s "localhost:8000/v1/architectures/$ARC/versions/$VER" -H "Authorization: Bearer $TOKEN" \
  | jq '[.components[].document.handle]'

# what changed between v1 and v2
curl -s "localhost:8000/v1/architectures/$ARC/diff?from=1&to=2" -H "Authorization: Bearer $TOKEN" | jq .

# restore v1 — this creates a PROPOSAL; the head does not move until a person accepts it
curl -s -X POST "localhost:8000/v1/architectures/$ARC/versions/$VER/restore" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{}' | jq

# the canvas document: DynamicComponent tree + connections
curl -s "localhost:8000/v1/architectures/$ARC/view" -H "Authorization: Bearer $TOKEN" \
  | jq '{revision, components: [.components[] | {handle, type, size: .ui.size, children: (.children.childIds // [])}]}'

# layout is last-write-wins and never touches the revision
curl -s -X PUT "localhost:8000/v1/architectures/$ARC/layout" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"nodes":{"'$VER'":{"position":{"x":40,"y":60},"size":{"width":400,"height":300}}}}' | jq '{revision, nodes}'
```

### Realtime

The API lifespan runs the outbox relay (rows → Redis channel `arch:{id}` → WebSocket). A ticket
authorises exactly one architecture, so the socket cannot subscribe to someone else's graph:

```bash
TICKET=$(curl -s -X POST localhost:8000/v1/ws/ticket -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d "{\"architecture\":\"$ARC\"}" | jq -r .ticket)
websocat "ws://localhost:8000/v1/ws?ticket=$TICKET"   # or any WS client
# -> {"type":"hello","architectures":["arc_…"],"expiresAt":"…"}
# apply a change set in another shell; the socket receives
# -> {"id":"evt_…","type":"graph.patched","ts":"…","architectureId":"arc_…","revision":2,"payload":{…}}
```

Delivery is at-least-once: dedupe by envelope `id`, and reconnect with a fresh ticket (60 s TTL).
`REALTIME_ENABLED=false` disables the relay when only the worker should publish.

### Terraform import and export

The example stack lives in [`examples/orders-infra/`](../examples/orders-infra/README.md) with a
committed `plan.json` (generated credential-free: `terraform init -plugin-dir
~/.terraform.d/plugin-cache`, `plan -refresh=false`, `show -json`). Import it, poll the job, accept
the proposal, export the version:

```bash
IMP=$(curl -s -X POST "localhost:8000/v1/projects/$PRJ/imports" -H "Authorization: Bearer $TOKEN" \
  -H "Idempotency-Key: $(uuidgen)" -F "architecture=$ARC" \
  -F "file=@examples/orders-infra/plan.json" | jq -r .id)
curl -s "localhost:8000/v1/imports/$IMP" -H "Authorization: Bearer $TOKEN" \
  | jq '{status, coverage, unmapped, proposalId}'
curl -s "localhost:8000/v1/imports/$IMP/logs" -H "Authorization: Bearer $TOKEN" \
  | jq -r '.data[] | "\(.payload.step) \(.payload.percent // "-")"'

PRP=$(curl -s "localhost:8000/v1/imports/$IMP" -H "Authorization: Bearer $TOKEN" | jq -r .proposalId)
curl -s -X POST "localhost:8000/v1/proposals/$PRP/accept" -H "Authorization: Bearer $TOKEN"
VER=$(curl -s "localhost:8000/v1/architectures/$ARC/versions" -H "Authorization: Bearer $TOKEN" \
  | jq -r '.data[0].id')

EXP=$(curl -s -X POST "localhost:8000/v1/architectures/$ARC/versions/$VER/exports" \
  -H "Authorization: Bearer $TOKEN" -H "Idempotency-Key: $(uuidgen)" \
  -H 'Content-Type: application/json' -d '{"target":"terraform"}' | jq -r .id)
curl -s "localhost:8000/v1/exports/$EXP" -H "Authorization: Bearer $TOKEN" \
  | jq '{status, bundleHash, diagnostics}'
curl -s "localhost:8000/v1/exports/$EXP/artifact" -H "Authorization: Bearer $TOKEN" -o module.zip
```

The job runs **in-process** by default (no worker required). `TERRAFORM_TEMPORAL_ENABLED=true`
routes it to the Temporal worker instead. Validation is `terraform fmt -check` offline; set
`TERRAFORM_PLUGIN_DIR=~/.terraform.d/plugin-cache` to also run `init -backend=false` + `validate`
(the diagnostics land on the export job). Without object storage the zip is kept under
`ARTIFACTS_DIR` (`var/artifacts/` by default); with S3 configured the job stores it there and `GET
/v1/exports/{id}` returns a presigned `downloadUrl`.

### Ports

Change these in `.env` if a port is taken:

```
API_PORT=8000
POSTGRES_PORT=5432
REDIS_PORT=6379
TEMPORAL_PORT=7233
TEMPORAL_UI_PORT=8080
LOCALSTACK_PORT=4566
```

## 7. Migrations

`migrations/versions/` contains `0001_enable_pgvector` and `0002_initial_schema` (73 tables in
13 module schemas). The environment is wired:

- `migrations/env.py` imports every module's `infrastructure.models` so Alembic sees one
  `Base.metadata`.
- `alembic.ini` points at `migrations/`, uses the settings-provided `DATABASE_URL`, and uses a
  timestamped revision filename template.
- Compose runs `migrate` before `api` and `worker`.

Create a new revision after changing models:

```bash
# 1. change models in app/modules/<module>/infrastructure/models.py
# 2. ensure the module is in MODULE_NAMES (so env.py imports it)
# 3. generate and review
make revision m="describe the change"

# 4. inspect the generated file under migrations/versions/
# 5. apply
make migrate
```

The data layer is already created by `0002_initial_schema`; new revisions are additive.

Rules:

- **Review every autogenerated revision.** Check types, indexes, unique indexes, nullability and
  data backfills. No FKs/CHECKs/triggers/server defaults by policy. Alembic cannot infer everything.
- Never edit a revision that has been applied to a shared environment; add a new one.
- Downgrades must be possible for dev; production rollbacks are forward fixes by default.
- Do not import application services in `migrations/env.py`; it must import models only.
- Timestamps are timezone-aware UTC; IDs are strings with prefixes; JSONB for graph/config
  documents.

Break-glass reset (local only, destroys data):

```bash
docker compose down -v
docker compose up -d --build
```

## 8. Object storage (R2 / LocalStack)

Artifacts are stored on **Cloudflare R2** when `R2_API_ENDPOINT`,
`CLOUDFLARE_R2_ACCESS_KEY_ID` and `CLOUDFLARE_SECRET_ACCESS_KEY` are set: the adapter uses
`R2_ARTIFACTS_BUCKET` when configured and otherwise the existing assets bucket (keys are namespaced
`icons/` vs `imports/`/`exports/`). The private bucket is provisioned once:

```bash
npx wrangler login
npx wrangler r2 bucket create octopoda-artifacts
# then in .env:
R2_ARTIFACTS_BUCKET=octopoda-artifacts
```

`uv run python -m scripts.r2_provision --check` reports both buckets (it falls back to the S3
credentials when the Cloudflare API token cannot manage R2). Do **not** enable an r2.dev domain on
the artifacts bucket: downloads are short-lived presigned URLs (or the authenticated API).

LocalStack is the fallback when R2 is not configured. Start the optional profile:

```bash
docker compose --profile aws up -d localstack
```

Create the bucket (not automated yet):

```bash
aws --endpoint-url=http://localhost:4566 s3 mb s3://octopoda-artifacts
aws --endpoint-url=http://localhost:4566 s3 ls
```

Configuration inside containers is already pointed at `http://localstack:4566`. From the host,
use `http://localhost:4566`. Object storage is only needed once version snapshots/artifacts are
implemented.

## 9. Production-like compose

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

The override:

- builds the multi-stage `runtime` target (no dev deps, non-root `app` user),
- removes bind mounts (`volumes: !reset []`),
- runs the API with 2 Uvicorn workers, no reload,
- runs the worker without Watchfiles,
- keeps the `migrate` service's `alembic upgrade head` command.

This is **not** a production deployment recipe. For a real environment you still need: managed
Postgres/Redis/Temporal, TLS termination, secrets management, network policies, private S3
with lifecycle rules, backups, and an isolated sandbox runtime. See
[`architecture.md`](architecture.md#13-deployment-topology).

## 10. Health, logs and debugging

```bash
# readiness detail
curl -s http://localhost:8000/ready | python -m json.tool

# follow only errors-ish output
docker compose logs -f api worker | grep -iE "error|exception|failed"

# shell + Python in the API environment
docker compose exec api python - <<'PY'
from app.core.config import get_settings
print(get_settings().model_dump())
PY

# DB tables (empty until the first migration)
docker compose exec postgres psql -U octopoda -d octopoda -c '\dt'

# Temporal namespaces
docker compose logs temporal-namespace
```

The Temporal worker logs `worker.started` with the task queue. If the worker starts but no
workflows execute, check that the API and worker use the same
`TEMPORAL_TASK_QUEUE`/namespace and that `temporal-namespace` completed.

## 11. Testing and CI-equivalent checks

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy app
uv run lint-imports
```

Or:

```bash
make test
make lint
```

The current tests do not need Postgres/Redis/Temporal: `tests/conftest.py` builds the app with
`Settings(environment="test")` and does not run the lifespan. Integration tests that need
infrastructure should use a Docker Compose test stack or testcontainers and be marked
separately (see [`../tests/README.md`](../tests/README.md)).

## 12. Common problems

| Problem | Cause | Fix |
| --- | --- | --- |
| `!reset` parse error | Compose < 2.24 | Upgrade Docker Compose |
| `api` exits immediately | `migrate` failed, dependency unhealthy, or port conflict | `docker compose ps -a`, `docker compose logs migrate api postgres` |
| `/ready` 503 with `database: error` | Postgres not up or wrong URL | Check `docker compose ps postgres`, logs, `DATABASE_URL` |
| `/ready` 503 with `redis: error` | Redis not up | `docker compose ps redis`, `docker compose logs redis` |
| `/ready` 503 with `temporal: error` | Temporal not connected | Check `temporal`, `temporal-schema`, `temporal-namespace` logs |
| `temporal-namespace` exits 1 | Temporal not healthy yet or DB creds wrong | It retries the health check; verify Postgres/Temporal logs and `.env` |
| `alembic` says “no changes detected” | Models not defined/imported | Define models, add module to `MODULE_NAMES`, regenerate |
| `alembic` says “target database is not up to date” | Unapplied revision | `make migrate` |
| Application tables absent | Migrations not applied | `make migrate`; check `alembic current` |
| Postgres init did not run | Volume already initialized | `docker compose down -v`, recreate |
| Port in use | Host port conflict | Change `*_PORT` in `.env` |
| `watchfiles` not found | Image built before deps changed | `docker compose build worker api` |
| `uv sync` fails on Python | Wrong interpreter | `uv python install 3.13`, `uv sync` |
| LocalStack bucket missing | Not auto-created | `aws --endpoint-url ... s3 mb ...` |
| `lint-imports` failure | Cross-module import or layer violation | Fix the import; only adapters may call another module's inbound port |

### Getting a clean slate

```bash
docker compose down -v
docker volume ls | grep octopoda     # should be empty
docker compose up -d --build
```

### Rebuilding after changes

| Change | Command |
| --- | --- |
| Python source under `app/` | Auto-reloads in `api`; worker uses Watchfiles |
| `pyproject.toml` / `uv.lock` | `docker compose build api worker` |
| Dockerfile | `docker compose build --no-cache api worker` |
| Compose file | `docker compose up -d` (recreates changed services) |
| Migrations | `make migrate` |
| Environment | `docker compose up -d` (recreates with new env) |

## 13. Related documents

- [Backend overview](../README.md)
- [Architecture](architecture.md)
- [Contributing](contributing.md)
- [Migrations](../migrations/README.md)
- [Docker assets](../docker/README.md)
- [Tests](../tests/README.md)

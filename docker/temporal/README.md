# Temporal assets

Local Temporal server configuration and bootstrap scripts for Docker Compose.

```
temporal/
├── dynamicconfig/development-sql.yaml   # development-only dynamic config
└── scripts/
    ├── setup-schema.sh                  # create/update Temporal schemas in Postgres
    └── create-namespace.sh              # wait for Temporal, create namespace if missing
```

## Services

| Service | Image | Role |
| --- | --- | --- |
| `temporal-schema` | `temporalio/admin-tools:1.32.2` | One-shot: create/upgrade schemas |
| `temporal` | `temporalio/server:1.32.2` | Temporal server (frontend, history, matching) |
| `temporal-namespace` | `temporalio/admin-tools:1.32.2` | One-shot: register `default` namespace |
| `temporal-ui` | `temporalio/ui:2.58.1` | Web UI at `http://localhost:8080` |

### `setup-schema.sh`

- Requires `POSTGRES_SEEDS`, `POSTGRES_USER`, `POSTGRES_PWD`.
- Uses `temporal-sql-tool --plugin postgres12` against the Temporal databases.
- Creates the database if missing, sets up schema at version `0.0`, then applies the versioned
  schema for `temporal` and `temporal_visibility`.
- Idempotent: safe to re-run on every stack start.

### `create-namespace.sh`

- Waits for `temporal operator cluster health` at `TEMPORAL_ADDRESS`.
- Creates `default` with 72 h retention if it does not exist; otherwise leaves it.
- Exits 0 when the namespace exists.
- `temporal` depends on `temporal-schema` completing successfully; `api`/`worker` depend on the
  namespace service completing.

### `development-sql.yaml`

Local-only dynamic config: max ID length and search-attribute cache refresh. Do not copy these
settings to production without a review.

## Ports and environment

| Variable | Compose default | Meaning |
| --- | --- | --- |
| `TEMPORAL_PORT` | `7233` | Frontend gRPC |
| `TEMPORAL_UI_PORT` | `8080` | UI HTTP |
| `TEMPORAL_HOST` | `temporal:7233` (container) | API/worker connection |
| `TEMPORAL_NAMESPACE` | `default` | Must match between API and worker |
| `TEMPORAL_TASK_QUEUE` | `octopoda-main` | Must match between API and worker |
| `DB` / `DB_PORT` | `postgres12` / `5432` | Temporal persistence |
| `POSTGRES_SEEDS` | `postgres` | Postgres host |
| `POSTGRES_USER` / `POSTGRES_PWD` | from `.env` | Local credentials |

## Commands

```bash
docker compose up -d temporal temporal-namespace
docker compose logs -f temporal temporal-schema temporal-namespace
open http://localhost:8080
```

Inspect namespaces:

```bash
docker compose run --rm temporal-namespace \
  temporal operator namespace describe --address temporal:7233 -n default
```

> The `temporal-namespace` service is one-shot; `docker compose ps -a` shows it as exited. That
> is expected.

## Rules

- Do not expose Temporal publicly; it is an internal service.
- Do not use `SKIP_SCHEMA_SETUP=false` with a manually managed schema; this stack sets it true
  because `temporal-schema` owns schema setup.
- Keep images pinned and compatible (`server`, `admin-tools` and `ui` versions).
- Do not store customer data or secrets in dynamic config or scripts.
- Production should use Temporal Cloud or a managed/HA deployment, not this single-node Compose
  setup.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| `temporal-schema` fails | Postgres healthy; credentials match; `docker compose logs postgres` |
| `temporal-namespace` exits 1 | Temporal frontend not healthy yet; it retries; check `temporal` logs |
| UI shows no namespace | `docker compose logs temporal-namespace`; rerun the one-shot service |
| Worker connects but no workflows run | API/worker task queue/namespace mismatch |
| Unknown namespace error | Namespace creation failed; run `temporal-namespace` again |
| Schema version mismatch after image upgrade | Let `temporal-schema` run; review Temporal upgrade notes |

## Related

- [Docker assets](../README.md)
- [Worker](../../app/worker/README.md)
- [Running](../../docs/running.md)
- [Temporal docs](https://docs.temporal.io/)

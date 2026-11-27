# Docker assets

Supporting files for the local Docker Compose stack and the Temporal services. The Compose
files themselves live at the repository root: [`../docker-compose.yml`](../docker-compose.yml)
and [`../docker-compose.prod.yml`](../docker-compose.prod.yml). The image is built by
[`../Dockerfile`](../Dockerfile).

## Contents

```
docker/
├── postgres/
│   └── init/01-create-dbs.sql       # creates Temporal databases on first boot
└── temporal/
    ├── dynamicconfig/
    │   └── development-sql.yaml     # local Temporal dynamic config
    └── scripts/
        ├── setup-schema.sh          # create/upgrade Temporal schemas (idempotent)
        └── create-namespace.sh      # wait for Temporal, register the namespace (idempotent)
```

## Compose topology

| Service | Image | Lifecycle | Purpose |
| --- | --- | --- | --- |
| `postgres` | `pgvector/pgvector:0.8.7-pg17-trixie` | long-running | App DB (pgvector) + Temporal DBs |
| `redis` | `redis:8.8.4-alpine` | long-running | Cache/pub-sub |
| `temporal-schema` | `temporalio/admin-tools:1.32.2` | one-shot | Apply Temporal schemas |
| `temporal` | `temporalio/server:1.32.2` | long-running | Temporal frontend/history/matching |
| `temporal-namespace` | `temporalio/admin-tools:1.32.2` | one-shot | Create `default` namespace |
| `temporal-ui` | `temporalio/ui:2.58.1` | long-running | Web UI at `:8080` |
| `migrate` | backend `dev` | one-shot | `alembic upgrade head` |
| `api` | backend `dev` | long-running | FastAPI |
| `worker` | backend `dev` | long-running | Temporal worker |
| `localstack` | `localstack/localstack` | optional profile `aws` | S3 emulation |

Startup order (enforced by health/dependency conditions):

```
postgres healthy
  ├─ temporal-schema (one-shot) → temporal → temporal-namespace (one-shot)
  └─ migrate (one-shot)
        └─ api, worker (wait for migrate + namespace + redis + postgres)
```

## Volumes

| Volume | Contents | Delete with |
| --- | --- | --- |
| `postgres-data` | App + Temporal databases | `docker compose down -v` |
| `redis-data` | Redis append-only file | `docker compose down -v` |
| `localstack-data` | Local S3 state | `docker compose down -v` |

Deleting volumes **destroys all local data**, including the Temporal schema. The stack recreates
them on the next start.

## Init scripts

`postgres/init/*.sql` runs only when the Postgres data directory is empty (first initialization).
It enables the `vector` extension and creates `temporal` and `temporal_visibility` in addition to
the app database created by the Postgres image. Existing volumes get `vector` from the Alembic
baseline migration.

Temporal scripts are idempotent and run every time the one-shot services start:

- `setup-schema.sh` creates/updates the Temporal and visibility schemas.
- `create-namespace.sh` waits for cluster health, then creates `default` if missing.

Application schema: `migrate` runs `alembic upgrade head`. `0001_enable_pgvector` enables the
`vector` extension and `0002_initial_schema` creates the 13 module schemas / 73 tables. See
[`../migrations/README.md`](../migrations/README.md) and [`../docs/data-model.md`](../docs/data-model.md).

## Common commands

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f api worker
docker compose logs -f temporal temporal-schema temporal-namespace
docker compose down
docker compose down -v                 # reset everything local
docker compose --profile aws up -d localstack
```

## Rules

- **No secrets in this folder.** Use `.env` (gitignored) for local credentials; production uses a
  secret manager.
- **No customer cloud credentials.** LocalStack uses dummy credentials; the backend never accepts
  AWS/GCP/Azure keys.
- Init SQL must be idempotent where it can re-run; the Postgres entrypoint only runs it once.
- Do not edit `postgres-data` or Temporal system tables by hand; use Alembic for the app schema.
- Pin image versions; do not use `latest`.
- Keep published ports configurable via `.env` (`*_PORT`).
- The Temporal admin tools are for local operations, not exposed as a product API.

## Extending

**Add a Postgres extension/init SQL**

1. Add `postgres/init/02-*.sql` (runs only on an empty volume).
2. Test with `docker compose down -v && up`.
3. Do not use init SQL for application tables — those belong in Alembic.

**Add a Temporal dynamic config**

1. Edit `temporal/dynamicconfig/development-sql.yaml`.
2. Restart `temporal` and confirm in logs.
3. Keep dev-only settings out of production.

**Add an image/service**

1. Update `docker-compose.yml` with a pinned image, healthcheck and resource limits.
2. Document it in this README and `docs/running.md`.
3. Do not start a replacement API server unless the product explicitly needs it; use the
   existing `dns web`/Compose stack.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| `temporal-schema` fails | Postgres healthy? Credentials in `.env` match? Logs show DB errors? |
| `temporal-namespace` exits 1 | Temporal frontend not healthy yet; it retries; check `temporal` logs |
| Temporal UI shows no namespace | Namespace creation failed; `docker compose logs temporal-namespace` |
| Application tables absent | Run migrations (`make migrate`); see [`../migrations/README.md`](../migrations/README.md) |
| Postgres init didn't run | Volume already initialized; `docker compose down -v` |
| LocalStack bucket missing | Create it manually with `aws --endpoint-url ... s3 mb ...` |
| Port conflict | Change `*_PORT` in `.env`; recreate the service |

## Related

- [Postgres init](postgres/README.md)
- [Temporal assets](temporal/README.md)
- [Running](../docs/running.md)
- [Backend overview](../README.md)

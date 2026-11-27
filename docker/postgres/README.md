# Postgres init

[`init/01-create-dbs.sql`](init/01-create-dbs.sql) runs **only on the first initialization of an
empty `postgres-data` volume** (the official Postgres image executes `/docker-entrypoint-initdb.d`
once).

```sql
CREATE EXTENSION IF NOT EXISTS vector;

CREATE DATABASE temporal;
CREATE DATABASE temporal_visibility;
```

- The **application database** (`POSTGRES_DB`, default `octopoda`) is created by the Postgres
  image, not by this script.
- The image is `pgvector/pgvector:0.8.7-pg17-trixie`; the `vector` extension is enabled here for
  new volumes and by the `0001_enable_pgvector` Alembic migration for existing volumes.
- Temporal needs its own databases; the backend does not use them.
- Alembic manages **only the application database**; it must never migrate the Temporal DBs.
- The Temporal schema is created/updated by
  [`../temporal/scripts/setup-schema.sh`](../temporal/scripts/setup-schema.sh).

## Adding init SQL

1. Add `02-<purpose>.sql` in this folder.
2. Make it idempotent where practical (`CREATE EXTENSION IF NOT EXISTS`, `DO $$ ... $$` guards).
3. Keep application tables out of init SQL — use Alembic.
4. Test from a clean volume:
   ```bash
   docker compose down -v
   docker compose up -d postgres
   docker compose logs postgres
   ```

Use cases that belong here: creating roles/extensions required before migrations (such as
`vector`), or creating separate databases. Everything that is part of the app schema belongs in a
migration.

## Reset

```bash
docker compose down -v
docker compose up -d --build
```

This destroys all local data. Do not run it against a shared environment.

## Direct access

```bash
docker compose exec postgres psql -U octopoda -d octopoda
docker compose exec postgres psql -U octopoda -d octopoda -c '\dt'
```

Credentials come from `POSTGRES_USER`/`POSTGRES_PASSWORD`/`POSTGRES_DB` in `.env`. Defaults are
for local development only.

## Rules

- No customer data, secrets or cloud credentials in init SQL or the volume.
- Pin the Postgres major version (17 in Compose) and keep it aligned with production.
- Do not commit a populated volume or `pg_dump` of customer data.
- Backups/restores are an operational concern; for local work, the reset above is sufficient.
- If an init script fails, Postgres exits; check `docker compose logs postgres` and fix before
  retrying (the volume may need to be removed).

## Related

- [Docker assets](../README.md)
- [Migrations](../../migrations/README.md)
- [Running](../../docs/running.md)

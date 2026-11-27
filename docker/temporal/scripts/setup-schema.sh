#!/bin/sh
# Creates/upgrades the Temporal schemas in Postgres (idempotent). Runs in temporalio/admin-tools.
set -eu
: "${POSTGRES_SEEDS:?}" "${POSTGRES_USER:?}" "${POSTGRES_PWD:?}"
SCHEMA_DIR=/etc/temporal/schema/postgresql/v12
TOOL="temporal-sql-tool --plugin postgres12 --ep ${POSTGRES_SEEDS} -p ${DB_PORT:-5432} -u ${POSTGRES_USER} --pw ${POSTGRES_PWD}"

for db in temporal temporal_visibility; do
  if [ "$db" = temporal ]; then dir="$SCHEMA_DIR/temporal/versioned"; else dir="$SCHEMA_DIR/visibility/versioned"; fi
  echo "==> $db"
  $TOOL --db "$db" create-database 2>/dev/null || true
  $TOOL --db "$db" setup-schema -v 0.0 2>/dev/null || true
  $TOOL --db "$db" update-schema -d "$dir"
done
echo "Temporal schema ready"

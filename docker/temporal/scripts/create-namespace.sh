#!/bin/sh
# Waits for the Temporal frontend, then registers the namespace (idempotent).
set -eu
ADDRESS="${TEMPORAL_ADDRESS:-temporal:7233}"
NAMESPACE="${DEFAULT_NAMESPACE:-default}"

until temporal operator cluster health --address "$ADDRESS" >/dev/null 2>&1; do
  echo "waiting for temporal at $ADDRESS..."; sleep 2
done
if temporal operator namespace describe --address "$ADDRESS" -n "$NAMESPACE" >/dev/null 2>&1; then
  echo "namespace $NAMESPACE exists"
else
  temporal operator namespace create --address "$ADDRESS" -n "$NAMESPACE" --retention 72h
  echo "namespace $NAMESPACE created"
fi

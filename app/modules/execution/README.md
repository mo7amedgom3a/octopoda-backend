# `execution` module

> **Status (30 Nov 2026):** user workspaces, the lifecycle workflow, terminal tickets and the
> ephemeral scan workflow are implemented. The Go engine (`../octopoda-execution-engine`) owns
> containerd/gVisor; this module owns the desired state, tenancy and tickets.

## What this module owns

- `execution.workspaces` and `execution.terminal_tickets` rows.
- `WorkspaceLifecycleWorkflow` for **user** workspaces: provision → ready ⇄ stop/start → delete,
  with a TTL timer and status recording.
- `SandboxRunWorkflow` for **ephemeral scan** workspaces: create row → provision → write files →
  execute commands → destroy, with compensation on every failure.
- Ed25519 terminal tickets (the engine/gateway verifies, never issues).

## Scan workspaces (evidence integration)

Evidence starts a scan only through Temporal (or its in-process local sandbox in development):

```
evidence.ScanWorkflow
  └─ child execution.SandboxRunWorkflow
       ├─ execution.create_scan_workspace   (Python activity → Postgres, commit, PENDING)
       ├─ ProvisionWorkspace                (Go activity, octopoda-execution queue)
       ├─ WriteWorkspaceFiles               (Go activity; paths confined to /workspace)
       ├─ ExecuteWorkspaceCommand × N       (Go activity; timeout + heartbeat)
       ├─ DestroyWorkspace                  (always, including compensation)
       └─ execution.record_workspace_status at each step
```

- The workspace uses the `scanner` image and `small` profile; no user-controlled image, runtime or
  network setting crosses the boundary.
- Scanner workspaces have their own cap (`EXECUTION_MAX_ACTIVE_SCANS_PER_ORG`, default 1); the
  user-workspace limit (`EXECUTION_MAX_ACTIVE_PER_ORG`) excludes them.
- The workspace is created with a `scan-<run_id>` idempotency key, so a Temporal retry reuses it.
- Status transitions are the same state machine as user workspaces; a failed provision goes
  `failed → deleting → deleted` (never leaves a half-provisioned sandbox behind).

## Contracts

| Direction | Contract |
| --- | --- |
| Python workflow → Go worker | `ProvisionWorkspace`, `WriteWorkspaceFiles`, `ExecuteWorkspaceCommand`, `DestroyWorkspace` on `octopoda-execution`; stable snake_case JSON in `octopoda-execution-engine/api/contracts` |
| Evidence → execution | `SandboxRunWorkflow` (name in `app.core.temporal.contracts`) with `input_version = 1`; request fixture in `tests/contract/execution/sandbox_run_request.json` |
| API → module | workspace routes under `/v1/projects/{project}/workspaces` and `/v1/workspaces/{workspace}` |

## Configuration

`EXECUTION_ENABLED`, `EXECUTION_TASK_QUEUE`, `EXECUTION_MAX_ACTIVE_PER_ORG`,
`EXECUTION_MAX_ACTIVE_SCANS_PER_ORG`, `EXECUTION_DEFAULT_TTL_MINUTES`,
`EXECUTION_MAX_TTL_MINUTES`, `EXECUTION_TICKET_*`.

The engine allowlist must include `scanner=<published scanner image>`; see
[`images/scanner`](../../../../octopoda-execution-engine/images/scanner/README.md).

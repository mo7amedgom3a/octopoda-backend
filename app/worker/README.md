# `app/worker/` — Temporal worker

Entry point for durable execution:

```bash
python -m app.worker.main
```

The worker is a **second runtime role** of the same application image. It connects to Temporal,
builds a worker for the configured task queue, registers the workflows/activities contributed
by every module plus the system ping, and runs until stopped.

> **Status:** the entrypoint, connection and worker construction are implemented. On start the
> worker initializes the database engine, so activities can open sessions, and runs every module's
> `ModuleSpec.worker_startup` hook. The `cost` module uses that hook to keep its pricing-ingest
> Temporal Schedule in place. Registered workflows: `SystemPingWorkflow` plus each module's
> `ModuleSpec.workflows` (terraform import/export, cost pricing ingest).

## How it works

```mermaid
sequenceDiagram
    autonumber
    participant W as app.worker.main
    participant C as core.temporal.client
    participant R as core.temporal.registry
    participant T as Temporal server
    participant A as activities

    W->>W: get_settings(), configure_logging()
    W->>C: connect_temporal(settings)
    C->>T: Client.connect(host, namespace)
    W->>R: build_worker(client, settings)
    R->>R: collect_workflows() = SystemPing + modules
    R->>R: collect_activities() = ping + modules
    R-->>W: Worker(task_queue, workflows, activities)
    W->>T: worker.run()
    T->>W: workflow task
    W->>A: execute activity (retries/timeouts)
    A-->>W: result
    W-->>T: workflow result
```

Key files:

| File | Responsibility |
| --- | --- |
| [`main.py`](main.py) | Loads settings/logging, connects, builds, runs. No business logic. |
| [`../core/temporal/client.py`](../core/temporal/client.py) | Shared Temporal client factory |
| [`../core/temporal/registry.py`](../core/temporal/registry.py) | Collects workflows/activities from `ModuleSpec`s |
| [`../core/temporal/worker.py`](../core/temporal/worker.py) | Constructs the `Worker` |
| [`../core/temporal/system.py`](../core/temporal/system.py) | System ping workflow/activity |

## Registration

Every module exposes:

```python
MODULE = ModuleSpec(
    name="terraform",
    router=router,
    workflows=(ImportWorkflow, ExportWorkflow),
    activities=(fetch_plan, sanitize_plan, parse_plan, render_hcl),
)
```

`collect_workflows()` and `collect_activities()` walk the registry once at startup. Rules:

- Register **classes** for workflows and **functions** for activities.
- Do not register the same workflow/activity twice; it fails at worker construction.
- Keep the system ping registered; it is the smoke test for worker connectivity.
- A module with no durable work uses empty tuples (the default).

See [`../../docs/contributing.md`](../../docs/contributing.md#6-workflows-and-long-running-work).

## Workflow vs activity

| | Workflow | Activity |
| --- | --- | --- |
| Runs in | Deterministic Temporal sandbox | Normal async Python process |
| May do I/O | **No** (network, DB, files, clock, random) | **Yes** |
| Retries | Temporal workflow task retries (limited) | Configurable retry policy |
| Duration | Long-lived orchestration (minutes–hours) | Bounded step (seconds–minutes) |
| Idempotency | Replay-safe deterministic code | Must be idempotent by design |
| Testing | `WorkflowEnvironment`/time-skipping | Plain unit/integration tests |

Put all network/DB/tool calls in activities. Keep workflow code small and deterministic; use
`workflow.now()`, `workflow.random()`/`workflow.uuid4()` if you need deterministic values.

## Task queue

`TEMPORAL_TASK_QUEUE` (default `octopoda-main`) is a deployment-level contract:

- API and worker must use the same namespace, queue and host.
- Different environments use different namespaces/queues; never share.
- Scale workers horizontally on the same queue; Temporal distributes tasks.

The API starts workflows through `get_temporal_client()`; it does not execute them in-process.
A long request returns `202` with a job/run resource and streams progress over WebSocket.

## Run it

### Docker Compose (normal path)

The `worker` service runs:

```bash
watchfiles --filter python "python -m app.worker.main" app
```

so code changes under `app/` restart the worker. It depends on Postgres, Redis, migrations and
the Temporal namespace.

```bash
docker compose logs -f worker
```

### Host

```bash
docker compose up -d postgres redis temporal temporal-namespace
uv run python -m app.worker.main
```

### Production-like

`docker-compose.prod.yml` overrides the command to `python -m app.worker.main` (no Watchfiles).

## Observability

- Startup logs `worker.started` with the task queue.
- Connection failures raise and exit; the process should be restarted by the orchestrator.
- Activities should log with workflow/run/job IDs and be traceable; never log secrets or raw
  plan values.
- Workflow failures are visible in Temporal UI (`http://localhost:8080` locally).
- Add metrics for activity duration/failures and queue lag when metrics land.
- Temporal's own retry history is the first debugging surface; do not build custom retry loops
  inside workflows unless compensating.

## Testing

- Unit-test activities as normal async functions with fakes for external tools.
- Test workflows with the Temporal test environment and mocked activities:
  ```python
  async with await WorkflowEnvironment.start_time_skipping() as env:
      worker = Worker(env.client, task_queue="test", workflows=[...], activities=[...])
      async with worker:
          result = await env.client.execute_workflow(...)
  ```
- Smoke-test the real worker by starting `SystemPingWorkflow` against a local Temporal.
- Keep workflow tests deterministic and fast; do not depend on wall-clock sleeps.
- Integration tests that need Temporal should be marked and run against Compose.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Worker exits at startup | Temporal host/namespace reachable? `temporal-namespace` completed? |
| Workflow stuck in `RUNNING` | No worker on the queue, wrong task queue, or activity retrying forever |
| `worker.started` but no tasks | API uses a different namespace/queue, or workflow never started |
| Code changes not picked up locally | Worker uses Watchfiles; otherwise restart the process |
| Duplicate workflow registration | Two `ModuleSpec`s list the same class/function |
| Activity fails with non-determinism | I/O/clock/random inside workflow code; move it to an activity |

## Related

- [Application shell](../README.md)
- [Shared kernel / Temporal](../core/README.md#temporal-temporal)
- [Architecture §8](../../docs/architecture.md#8-async-workflows-temporal)
- [Running / Docker](../../docs/running.md)

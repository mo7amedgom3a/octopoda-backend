# Agent API and frontend integration

This guide documents the internal Octopoda agent API: how to create a session, send a request,
read the result, and stream progress into the frontend.

> **Current implementation:** the API and recorded tool layer are wired to the deterministic
> `mock` runtime (`mock/rules-v1`), not a provider-backed LLM. The mock uses keyword routing and
> rule-based recipes, but it calls the real scoped tools and can create a real warehouse proposal.
> The frontend agent route is still a placeholder; the frontend flow below is the integration
> contract, not a claim that the UI is already wired.

See the [agents module contract](../app/modules/agents/README.md), the
[mock runtime notes](../app/modules/agents/mock/README.md), and the backend
[run guide](running.md).

## Requirements and authorization

- Start the backend and apply migrations through head: `uv run alembic upgrade head`.
  Agent runs need the `agents` tables from migration `0010_agent_runs_agent_report`.
- Use a user bearer token or a project-scoped API token. The dev-token endpoint is for local/test
  environments only; do not use it as production authentication.
- Reading sessions/runs requires viewer access. Starting a session or sending/cancelling a run
  requires the engineer role (or the matching proposal scope).
- IDs in the API are public IDs: project `prj_…`, architecture `arc_…`, session `ags_…`,
  run `run_…`, proposal `prp_…`.
- The agent can create a proposal, but it cannot approve it, write the graph directly, or apply
  infrastructure changes. A person reviews and accepts a proposal separately.

All paths below are relative to the API origin and include the `/v1` prefix.

## Endpoint reference

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/v1/agents` | Runtime/model, agent catalog, tool schemas, and event names |
| `POST` | `/v1/projects/{projectId}/agent/sessions` | Start a session scoped to one architecture |
| `POST` | `/v1/agent/sessions/{sessionId}/messages` | Add a user message and start a run (`202 Accepted`) |
| `GET` | `/v1/agent/runs/{runId}` | Read run status, structured report, proposal ID, and tool calls |
| `GET` | `/v1/agent/sessions/{sessionId}` | Read session, transcript, recent runs, and tool calls |
| `POST` | `/v1/agent/runs/{runId}/cancel` | Cancel a run that is still running |
| `POST` | `/v1/ws/ticket` | Create a short-lived ticket for architecture WebSocket events |
| `WS` | `/v1/ws?ticket={ticket}` | Receive realtime events for the ticket's architecture |
| `POST` | `/v1/proposals/{proposalId}/accept` | Human acceptance of a proposal; creates the corresponding warehouse change |

### Agent catalog

`GET /v1/agents` requires `Authorization: Bearer <token>`. It returns:

- `runtime` and `model`: the active runtime identifiers.
- `agents`: entries with `kind`, `code`, `name`, `description`, `tools`, and `produces`.
- `tools`: entries with `name`, `description`, JSON Schema `parameters`, and `writes`.
- `streamEvents`: event types the API can emit.

Use this endpoint as the source of truth for the active agent/tool catalog instead of hard-coding
it in a client. In the current mock runtime, agent kinds are `planner`, `chat`, `iac`, `security`,
`cost`, `reviewer`, and `advisor`. The `chat` kind is the default when `agent` is omitted.
`writes: true` identifies `propose_changes`; it writes a proposal, not the architecture. There is
no apply or cloud-deletion tool.

### Start a session

```http
POST /v1/projects/{projectId}/agent/sessions
Authorization: Bearer <token>
Content-Type: application/json
```

```json
{
  "architectureId": "arc_...",
  "title": "Orders architecture",
  "client": "studio"
}
```

`architectureId` is required and must belong to the path's project. `title` is optional (up to
200 characters); `client` defaults to `studio`.

The `201 Created` response is a session object:

```json
{
  "id": "ags_...",
  "projectId": "prj_...",
  "architectureId": "arc_...",
  "title": "Orders architecture",
  "client": "studio",
  "status": "active",
  "tokensUsed": 0,
  "createdAt": "2026-12-01T20:00:00Z",
  "updatedAt": "2026-12-01T20:00:00Z",
  "streamChannel": "arch:arc_..."
}
```

Keep the returned `id` for subsequent requests. The session is scoped to the architecture; the
agent does not receive arbitrary project or tenant data.

### Send a message

```http
POST /v1/agent/sessions/{sessionId}/messages
Authorization: Bearer <token>
Idempotency-Key: <new-unique-key-for-this-message>
Content-Type: application/json
```

```json
{
  "text": "Add an SQS queue with a dead-letter queue for order processing.",
  "agent": "iac"
}
```

Input fields:

| Field | Required | Rules |
| --- | --- | --- |
| `text` | yes | 1–8,000 characters; whitespace-only text is rejected |
| `agent` | no | `planner`, `chat`, `iac`, `security`, `cost`, `reviewer`, or `advisor`; defaults to `chat` |
| `context` | no | Currently only `proposalId` is retained, for example `{"proposalId":"prp_..."}` when invoking the reviewer |

The `Idempotency-Key` header is required. Repeating the same request with the same key replays the
original run; reusing that key for a different request returns `409`. A second message while a run
is active in the same session also returns `409`.

The `202 Accepted` response contains the newly started run and the stream subscription details:

```json
{
  "run": {
    "id": "run_...",
    "sessionId": "ags_...",
    "agent": "iac",
    "model": "mock/rules-v1",
    "status": "running",
    "proposalId": null,
    "report": null,
    "error": null,
    "inputTokens": 0,
    "outputTokens": 0,
    "startedAt": "2026-12-01T20:01:00Z",
    "finishedAt": null,
    "toolCalls": []
  },
  "streamChannel": "arch:arc_...",
  "streamEvents": [
    "agent.node",
    "agent.token",
    "agent.tool_call",
    "agent.tool_result",
    "agent.proposal",
    "agent.done",
    "agent.error"
  ]
}
```

Treat the response as an acknowledgement, not the final answer. The run is started after the
message transaction commits.

### Read the result and transcript

Poll `GET /v1/agent/runs/{runId}` until `status` is terminal. Run statuses are `running`,
`succeeded`, `failed`, `interrupted`, or `cancelled`. The final run contains:

- `proposalId`: a proposal ID when the agent made a proposal; otherwise `null`.
- `report`: runtime-specific structured output. For the mock, this may include `plan`, `agents`,
  `review`, `notes`, `advice`, and/or `cost`. Its shape varies by agent and is not a fixed schema.
- `error`: structured failure information, or `null`.
- `toolCalls`: recorded calls with `tool`, `status`, `policyDecision`, `args`, `result`,
  `latencyMs`, and timestamps.

The assistant's user-facing text is in `messages[].text` from
`GET /v1/agent/sessions/{sessionId}`. That response also returns `session`, ordered `messages`,
and recent `runs`. Message entries include `role`, `text`, `agent`, `runId`, `proposalId`, and
`sources`.

Do not auto-accept a returned proposal. Show its diff/details and ask a person to accept it with
`POST /v1/proposals/{proposalId}/accept`.

### Cancel a run

```http
POST /v1/agent/runs/{runId}/cancel
Authorization: Bearer <token>
```

The response is the updated run. A completed run is returned unchanged. A cancelled run does not
produce a proposal.

## Realtime events

The `streamChannel` value identifies the architecture channel. To receive it, request a
WebSocket ticket using the architecture ID:

```http
POST /v1/ws/ticket
Authorization: Bearer <token>
Content-Type: application/json
```

```json
{"architecture": "arc_..."}
```

The response includes `ticket`, `architectureId`, `expiresAt`, and `ttlSeconds` (60 seconds).
Connect promptly to `ws://<api-host>/v1/ws?ticket=<ticket>` or `wss://...` in production. The
server sends a `hello` message after connecting. The ticket scopes the socket to the architecture;
the socket subscribes to it automatically.

Realtime messages use the common envelope:

```json
{
  "id": "evt_...",
  "type": "agent.token",
  "ts": "2026-12-01T20:01:01Z",
  "architectureId": "arc_...",
  "revision": null,
  "payload": {
    "sessionId": "ags_...",
    "runId": "run_...",
    "seq": 2,
    "text": "Working on the proposal..."
  }
}
```

Useful event payloads:

| Type | Payload highlights | Frontend use |
| --- | --- | --- |
| `agent.node` | `sessionId`, `runId`, `seq`, `node`, `agent`, `detail` | Show current stage |
| `agent.token` | `sessionId`, `runId`, `seq`, `text` | Append streamed reply text |
| `agent.tool_call` | `toolCallId`, `tool`, `arguments` | Show a tool activity indicator |
| `agent.tool_result` | `toolCallId`, `tool`, `ok`, `denied`, `latencyMs`, `summary` | Complete the activity indicator |
| `agent.proposal` | `proposalId`, `title`, `costDelta` | Show proposal-ready state/link |
| `agent.done` | `status`, `proposalId` | Mark the run complete, then refresh run/session |
| `agent.error` | `error` | Show a visible failure state |

Events are delivered at least once. Dedupe on envelope `id`, and use payload `sessionId`,
`runId`, and `seq` to associate/update the active chat. The frontend should refetch the run or
transcript after `agent.done` (or after reconnect) so it can recover the authoritative final
report. The WebSocket may also carry events for other sessions on the same architecture; filter
them by the current session/run.

## Try it locally with curl

Start the stack and apply migrations using the [run guide](running.md). The following uses the
local-only dev-token endpoint and the default `acme` organization; do not use this authentication
flow outside local/test.

1. Get a dev token and copy `accessToken` from the response:

   ```bash
   API=http://localhost:8000
   curl -sS -X POST "$API/v1/auth/dev-token" \
     -H 'Content-Type: application/json' \
     -d '{"email":"dev@octopoda.local"}'
   ```

   ```bash
   TOKEN='<paste accessToken here>'
   ```

2. Create a project under the dev organization, then an architecture in that project. Copy each
   response's `id` into the variables:

   ```bash
   curl -sS -X POST "$API/v1/orgs/acme/projects" \
     -H "Authorization: Bearer $TOKEN" \
     -H 'Content-Type: application/json' \
     -d '{"name":"Agent demo"}'
   PROJECT_ID='prj_<copy-from-response>'

   curl -sS -X POST "$API/v1/projects/$PROJECT_ID/architectures" \
     -H "Authorization: Bearer $TOKEN" \
     -H 'Content-Type: application/json' \
     -d '{"name":"orders-api","region":"us-east-1"}'
   ARCH_ID='arc_<copy-from-response>'
   ```

3. Start a session and save its `id`:

   ```bash
   curl -sS -X POST "$API/v1/projects/$PROJECT_ID/agent/sessions" \
     -H "Authorization: Bearer $TOKEN" \
     -H 'Content-Type: application/json' \
     -d "{\"architectureId\":\"$ARCH_ID\",\"title\":\"Agent demo\"}"
   SESSION_ID='ags_<copy-from-response>'
   ```

4. Ask the IaC agent to propose a change. Use a new idempotency key for each distinct message;
   replace the sample key if you run this again:

   ```bash
   curl -sS -X POST "$API/v1/agent/sessions/$SESSION_ID/messages" \
     -H "Authorization: Bearer $TOKEN" \
     -H 'Idempotency-Key: agent-demo-message-001' \
     -H 'Content-Type: application/json' \
     -d '{"text":"Add an SQS queue with a dead-letter queue for order processing.","agent":"iac"}'
   ```

   Copy `run.id` from the response, then check it until its status is no longer `running`:

   ```bash
   RUN_ID='run_<copy-from-response>'
   curl -sS "$API/v1/agent/runs/$RUN_ID" \
     -H "Authorization: Bearer $TOKEN"
   ```

5. Read the assistant message and proposal reference from the session transcript:

   ```bash
   curl -sS "$API/v1/agent/sessions/$SESSION_ID" \
     -H "Authorization: Bearer $TOKEN"
   ```

   If `proposalId` is present, inspect the proposal and accept it only after a human has reviewed
   its diff.

For the complete live lifecycle, use the focused integration coverage in
[`tests/integration/test_agents_api.py`](../tests/integration/test_agents_api.py). It exercises
request → proposal → human acceptance, plus run status, transcript, tool records, idempotency, and
tenant scoping.

## Frontend flow and current status

The current frontend route
[`agent.tsx`](../../octopoda-front/src/routes/architectures/$architectureId/agent.tsx) renders a
placeholder. The agent feature's [API](../../octopoda-front/src/features/agent/api/index.ts),
[service](../../octopoda-front/src/features/agent/services/index.ts), [hooks](../../octopoda-front/src/features/agent/hooks/index.ts),
[store](../../octopoda-front/src/features/agent/store/index.ts), and [WebSocket client](../../octopoda-front/src/shared/api/ws-client.ts)
are not wired yet. The intended browser flow is:

1. Resolve the current architecture and its project ID; keep both public IDs in the route/query
   state.
2. On entering the agent page, create a session with
   `POST /v1/projects/{projectId}/agent/sessions`; retain `session.id` and load prior messages if
   resuming an existing session.
3. Submit the composer text to
   `POST /v1/agent/sessions/{sessionId}/messages` with a fresh `Idempotency-Key`. Render the user
   message immediately and the returned run as `running`.
4. Request `/v1/ws/ticket` for the architecture, connect to `/v1/ws`, and subscribe to the
   architecture event stream. Render stage/tool events as activity, append `agent.token` text,
   and show the proposal when `agent.proposal` arrives.
5. On `agent.done`, fetch the run and transcript to render the final assistant text, report,
   sources, tool-call history, and proposal diff. Offer a separate human accept action; never
   accept automatically.
6. On error, cancellation, refresh, or socket reconnect, show a clear state and fetch the run
   endpoint as the source of truth. Deduplicate events by envelope `id`.

Frontend implementation notes:

- Use the shared HTTP client and validate responses with the feature's Zod schemas. The shared
  client currently maps its `idempotencyKey` option to `X-Octopoda-Idempotency-Key`, while this
  backend route currently requires the exact `Idempotency-Key` header. The agent API wrapper must
  send `Idempotency-Key` explicitly (for example via the request's `headers`) or the backend
  contract must be deliberately changed in both places.
- Keep server-owned transcript/run data in TanStack Query; use local feature state only for
  transient UI state such as the active run, draft text, and socket connection.
- Obtain a fresh WebSocket ticket when connecting/reconnecting. The ticket is short-lived and
  must not be stored as a long-lived credential.
- Show the structured report and assistant message separately: `report` is agent-specific JSON;
  the transcript message is the user-facing answer.
- `GET /v1/agents` is the catalog; use it to populate agent choices and tool activity labels.

The generic frontend HTTP client is
[`http-client.ts`](../../octopoda-front/src/shared/api/http-client.ts); the current feature
placeholder is not yet a working agent UI.

# Warehouse change-set protocol

> **Status: implemented (29 Nov 2026).** `envelope.py`, `ops.py`, `pipeline.py`, `validators.py`
> and `conflict.py` all exist; the pipeline is pure and the only writer of graph state. This
> README is the contract the implementation satisfies. Build order and the places where the code
> settled an open question: [../../PLAN.md](../../PLAN.md) and
> [../../README.md](../../README.md#decisions-taken-2829-nov-2026).

The change-set package defines **how the warehouse mutates**. A change set is a typed,
atomic, attributable, replayable description of a graph change, based on a known revision.

## Files

| File | Responsibility |
| --- | --- |
| `envelope.py` | Envelope, request hash (idempotency), status machine |
| `ops.py` | Typed operations (`ChangeOp` discriminated union, 11 ops) |
| `codes.py` | The stable `OCTO_WH_*` strings (no imports: the domain stays free of `app.core`) |
| `pipeline.py` | Pure plan builder: temp ids, ordered apply, JSON-Pointer edits, content hashes |
| `validators.py` | Structural rules: kinds, handles, containment, cycles, edges, unsupported ops |
| `conflict.py` | Field-authority conflict detection (`user` path vs a `terraform` writer) |

The surrounding domain (`entities.py`, `provenance.py`, repositories) and application service
live in the parent module; see [`../../README.md`](../../README.md).

## Envelope

```json
{
  "id": "cs_01J8Z1",
  "projectId": "prj_01J8",
  "architectureId": "arc_01J8Z3",
  "baseRevision": 41,
  "actor": { "type": "user", "id": "usr_01", "name": "Mohamed" },
  "source": { "component": "dsl", "version": "0.3.0", "ref": "orders.octo:14" },
  "idempotencyKey": "dsl-arc_01J8Z3-41-7f2c",
  "ops": [],
  "status": "proposed",
  "approval": { "required": false, "approvedBy": null },
  "createdAt": "2026-11-22T10:14:00Z"
}
```

| Field | Rule |
| --- | --- |
| `id` | Server-assigned `cs_…`; never client-chosen |
| `architectureId` | Must resolve to the actor’s org/project (404 otherwise) |
| `baseRevision` | Required; must equal the current graph revision unless an explicit safe rebase is allowed |
| `actor` | Resolved from auth, never trusted from the body |
| `source` | `canvas`, `dsl`, `agent`, `import`, `template`, `mcp`, `restore`; includes optional ref/version |
| `idempotencyKey` | Unique per architecture; replay returns the original result |
| `ops` | Non-empty for a semantic change; ordered; all-or-nothing |
| `approval` | Required for destructive/policy-relevant changes; approver must be authorized |

### Status machine

```
proposed ──validate──▶ validated ──(approval if required)──▶ approved ──apply──▶ applied
    │                      │                                      │
    ├──▶ rejected          ├──▶ conflicted ──resolution──▶ validated
    └──▶ superseded        └──▶ rejected
```

| Status | Meaning |
| --- | --- |
| `proposed` | Accepted by the API, awaiting validation |
| `validated` | Schema/catalog/graph/policy checks pass |
| `approved` | Human/policy approval recorded |
| `applied` | Applied atomically; revision incremented; change log/outbox written |
| `rejected` | Failed a blocking check; reason + paths retained |
| `conflicted` | Field authority/concurrent/structural conflict; needs resolution |
| `superseded` | A newer change set based on a later revision replaced it |

Terminal: `applied`, `rejected`, `superseded`. A conflict is not terminal until resolved or
expired.

## Operations

Internal names should be one canonical set; the API may expose a different vocabulary (D2).

| Op | Payload | Rules |
| --- | --- | --- |
| `component.add` | `{component}` | Server assigns ID if absent; kind/parent/handle validated; no duplicate handle |
| `component.update` | `{targetId, path, value, previous?}` | JSON Pointer path; `previous` enables an optimistic field check; authority rules apply |
| `component.reparent` | `{targetId, parentId}` | Validate allowed parent, no cycle, update containment; layout may cascade client-side |
| `component.remove` | `{targetId, cascade: "edges"}` | Soft delete; edges handled explicitly; evidence retained/orphaned |
| `edge.add` | `{edge}` | Both endpoints active in the same architecture; intent allowed; actions valid |
| `edge.update` | `{targetId, path, value}` | Same rules as component update |
| `edge.remove` | `{targetId}` | Soft delete |
| `layout.update` | `{viewId, targetId, patch}` | **Not accepted here**; layout is a separate module/LWW document |
| `evidence.attach` | `{evidence}` | Append-only, immutable, already persisted; never mutates graph |
| `version.create` | `{label, decisionRecord}` | Internal; coordinated with `versions` after apply |
| `proposal.resolve` | `{changeSetId, resolution, patch?}` | `mine|theirs|merge`; records the decision |

Rules:

- All ops apply or none.
- Do not mix semantic and layout ops in one change set; reject/split.
- Do not delete a component another change set is editing; the later one conflicts.
- `evidence.attach` may only reference existing immutable evidence.
- IDs/handles: server assigns stable IDs; a rename changes the handle, not the ID. A client
  cannot supply `id`; `tempId` is the only client-chosen identity, unique within the set.
- `tempId` references: `component.add.parentId`, `edge.add.fromId`/`toId`,
  `component.reparent.parentId`. `component.update|reparent|remove` and `edge.update|remove`
  address an **existing** row by id — an add carries the full initial state, so add-then-edit
  is two change sets (widen `targetId` to accept a temp id before designing for it).
- Operations are deterministic and validated in a stable order (adds/updates before removes
  where the graph permits) so replay is consistent.

## Validation pipeline

In order:

1. **Schema** — envelope + each op is structurally valid.
2. **Authorization** — actor may write the architecture; role/scope; token limits.
3. **Revision** — `baseRevision` matches the current revision, or a safe rebase is allowed.
4. **Catalog** — kind exists; config schema; allowed parents; companions; edge intents/actions.
5. **Graph** — single parent; no containment cycle; endpoints active; no duplicate handles;
   no cross-architecture references.
6. **Policy** — org policy: region allowlist, no public databases, destructive approval,
   protected fields.
7. **Conflict** — field authority, concurrent edit, stale import; produce both sides.
8. **Apply** — transaction: ops, revision++, change log, outbox; version if requested.

Results:

```json
{
  "ok": false,
  "issues": [
    {
      "code": "OCTO_WH_400_INVALID_PARENT",
      "severity": "error",
      "message": "aws_rds requires parent aws_subnet (private) or aws_db_subnet_group",
      "path": "/ops/0/component/parentId",
      "suggestion": "Move orders-db under private-a"
    }
  ]
}
```

- Stable codes; `path` points to the offending op/field.
- Warnings do not block; errors do.
- No partial apply on any error.

## Apply semantics

Inside one database transaction:

1. Re-check the revision (guard against races).
2. For each op: mutate the graph state, append provenance entries, update the change log.
3. Increment the architecture revision exactly once.
4. Write the outbox event(s).
5. Create the version (coordinated with `versions`) if requested.
6. Commit.

After commit:

- Publish `graph.patched` / `change_set.status` / `version.created`.
- Return `{changeSet, version}` to the caller.

On failure: roll back everything; mark the change set `rejected` with issues; the client may fix
and resubmit with the same or a new idempotency key (document which).

### Idempotency

- Unique `(architecture_id, idempotency_key)`.
- Replaying the same key returns the original change set/version, not a new revision.
- A different payload with the same key is a **conflict**, not an overwrite.
- Store keys for at least 7 days (or as long as the change set is retained).
- The API `Idempotency-Key` header maps to this field; adapters must send one.

### Optimistic concurrency

- Stale `baseRevision` → `409` with `{currentRevision, conflictingPaths}`.
- Rebase only if:
  - the change set is marked `rebaseable`, and
  - its ops do not touch paths changed since the base.
- Otherwise reject with the conflicting paths; the client refetches.
- Never “last write wins” for semantic fields.

## Conflicts and authority

Field authority:

| Authority | Writer | Example |
| --- | --- | --- |
| `user` | Human via canvas/DSL/property panel | `multi_az`, `timeout`, `actions` |
| `terraform` | Import from plan/HCL | `instance_class`, `engine_version` |
| `cloud` | Observed state (post-MVP) | actual tags/instance type |
| `derived` | Warehouse computation | `injected`, `effective`, companions |
| `evidence` | Scanners/cost/proofs | findings, measured latency |

Rules:

1. Never overwrite a `user`-authored field silently.
2. A proposal touching a user field becomes a **conflict** with a diff and reason.
3. The user chooses **mine / theirs / merge**; merge only for object/array paths where a
   three-way merge is unambiguous.
4. Record the resolution in the change log and the version decision record.
5. `terraform`/`derived` proposals may auto-apply only if the change set is marked
   `auto_apply_if_clean`, validation passes and no user-owned path is touched.
6. Unresolved conflicts expire to `superseded` after 14 days (policy), retaining the incoming
   proposal as evidence.

Conflict types:

| Type | Example | Resolution |
| --- | --- | --- |
| Field authority | User set `multi_az=true`; Terraform says `false` | User choice |
| Concurrent edit | Two users change `instance_class` at rev 41 | 409; rebase/discard |
| Structural | One deletes a subnet; another adds a child | Conflict; cannot both apply |
| Stale import | Import based on an old plan | Re-import or apply as proposal |
| Evidence | Two scans disagree | Both retained; latest displayed |
| Layout | Two users move a node | LWW in `layout`; not a semantic conflict |

## Proposals and restore

- A proposal is a change set not yet applied, plus title/rationale/author/diff.
- Imports/agents/MCP always produce proposals; a human/policy accepts.
- Accepting runs the same pipeline (rebase if needed) and creates a version.
- Rejecting closes with a reason; the change set is retained.
- Restore reads an immutable version snapshot and creates a restore **proposal**; it never
  overwrites the head.

## Stable error codes (examples)

| Code | Status | Meaning |
| --- | --- | --- |
| `OCTO_WH_400_INVALID_OP` | 400 | Malformed op |
| `OCTO_WH_400_INVALID_KIND` | 400 | Unknown catalog kind |
| `OCTO_WH_400_INVALID_PARENT` | 400 | Containment rule violated |
| `OCTO_WH_400_CYCLE` | 400 | Containment cycle |
| `OCTO_WH_400_INVALID_EDGE` | 400 | Endpoint/intent/action invalid |
| `OCTO_WH_401_UNAUTHORIZED` | 401 | Missing/invalid auth |
| `OCTO_WH_403_FORBIDDEN` | 403 | Role/scope insufficient |
| `OCTO_WH_404_NOT_FOUND` | 404 | Architecture/component not in scope |
| `OCTO_WH_409_STALE_REVISION` | 409 | Base revision is not head |
| `OCTO_WH_409_CONFLICT` | 409 | Field authority/concurrent/structural conflict |
| `OCTO_WH_409_APPROVAL_REQUIRED` | 409 | Destructive change needs approval |
| `OCTO_WH_422_SCHEMA` | 422 | Envelope/op schema invalid |
| `OCTO_WH_409_IDEMPOTENCY_MISMATCH` | 409 | Same key, different payload |

Codes are API contract; add, don’t rename.

## Invariants and tests

- Atomicity: no rows/revision on failure.
- Idempotency: replay returns original; different payload with same key conflicts.
- Concurrency: stale base → 409; safe rebase only; no lost update.
- Authority: user field not overwritten silently; both sides shown.
- Validation order and stable paths/codes.
- Revision increments exactly once; change log matches applied ops.
- Outbox event written in the same transaction.
- Version creation fails closed (no graph revision without its requested version).
- Soft delete/evidence retention; no silent loss.
- Tenant isolation on every op/target.
- Replay/audit reconstructs the action.

## Resolved while building P2

1. **Op naming (D2):** one vocabulary, `component.add` … `edge.remove`, used by the API too.
2. **Idempotency payload hash:** `envelope.canonical_hash` over `{baseRevision, source, origin,
   ops}`, recomputed from the stored row; a mismatch is `409 OCTO_WH_409_IDEMPOTENCY_MISMATCH`.
3. **Validation order:** schema → authz → replay → head → validate → conflict → claim → apply.
   Validation and conflict detection write nothing, so a rejected change set never consumes a
   revision. The claim is the only serialisation point.
4. **Event publishing:** rows are written to `core.outbox_events` in the same transaction; the
   relay is M-RT-01.
5. **Partial validation:** all issues of the current stage are collected and returned together
   (`details.issues`); nothing is applied.

Still open: version transaction boundary (D4), rebase policy, change-log retention.

## Related

- [Warehouse module](../../README.md)
- [Modules index](../../../README.md)
- [Architecture](../../../../../docs/architecture.md)
- [Sync contracts §2–§7](../../../../../../docs/product_context/08-architecture-sync-contracts.md#2-warehouse-invariants)
- [API/data structures: changes and versions](../../../../../../docs/product_context/api-data-structure.md)

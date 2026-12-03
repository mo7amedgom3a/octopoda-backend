# `insights`: org dashboards (read-only)

Answers the dashboard pages in one request each. It owns **no tables** and writes nothing of its
own. It reads other modules only through their batched stats ports, wired in `app/api/deps.py`:

| Need | Port (owner) |
| --- | --- |
| Org architectures and project names | `ProjectsDirectory` (projects) |
| Latest version, versions in the last 7 days, recent versions | `VersionStats` (versions) |
| Latest saved estimate and category totals, latest scan findings, top rules, expiring waivers, per-version totals | `EvidenceStats` (evidence) |
| Open proposals | `ProposalStats` (warehouse) |
| Sync Health per project | `SyncPort.project_health` (sync) |
| Priced regions | `PricedRegions` (cost) |
| Recent audit events (admins only) | `RecentActivity` (audit) |

## Routes

- `GET /v1/orgs/{org}/architectures?projectId=&environment=&region=`
- `GET /v1/orgs/{org}/overview`
- `GET /v1/orgs/{org}/cost-summary`
- `GET /v1/orgs/{org}/security-summary`
- `GET /v1/architectures/{a}/cost-history?limit=`

## How the numbers are computed

- Cost comes from each architecture's newest **saved** estimate, never a live estimate. When there
  is none, `costStatus` says why: `not_scanned`, `unsupported_region`, `unsupported_provider` or
  `no_estimate`. The page does not fail.
- Findings are the open findings of the version of the newest finished run, the same version the
  findings API defaults to. Waiver expiry is evaluated first, as that API does.
- Each read is a few grouped queries for the whole org. Sync Health makes one read per project.

## Access

- People need the viewer role. Tokens need both `arch:read` and `evidence:read`.
- A token pinned to some projects only sees those projects.
- An org the caller does not belong to returns 404.

"""Release smoke test for the GitHub integration (mock source; the webhook path needs an App).

Proves the loop end to end against a live API:

1. dev sign-in, a throwaway org/project/architecture;
2. bind ``octopoda-examples/orders-infra`` (the mock source);
3. pull now and wait for the sync;
4. the report has a plan, an import and a verdict, and the PR-comment markdown renders;
5. a second pull with the same Idempotency-Key replays instead of scanning again;
6. the sync history and the pull-request list answer 200.

With ``--webhook-secret`` it also posts a signed ``push`` delivery so the webhook path is exercised
(only useful against a deployment with ``GITHUB_ENABLED=true`` and a ``github`` binding).

    uv run python -m scripts.git_smoke
    uv run python -m scripts.git_smoke --base-url https://<tunnel-host>

Exit code 0 means every required check passed; 1 prints the failing check.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import sys
import time
import uuid
from typing import Any

import httpx

REPO = "octopoda-examples/orders-infra"
TERMINAL = {"succeeded", "failed"}


class SmokeError(RuntimeError):
    pass


def _ok(response: httpx.Response, what: str) -> dict[str, Any]:
    if response.status_code >= 400:  # noqa: PLR2004 - HTTP semantics
        raise SmokeError(f"{what} -> {response.status_code}: {response.text[:800]}")
    return response.json()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _tenant(client: httpx.Client) -> dict[str, Any]:
    email = f"smoke+git-{uuid.uuid4().hex[:8]}@octopoda.local"
    token = _ok(client.post("/v1/auth/dev-token", json={"email": email}), "dev-token")["accessToken"]
    headers = _auth(token)
    slug = f"smoke-git-{uuid.uuid4().hex[:8]}"
    org = _ok(
        client.post("/v1/orgs", headers=headers, json={"name": "Smoke git", "slug": slug}),
        "create org",
    )["organization"]
    project = _ok(
        client.post(f"/v1/orgs/{slug}/projects", headers=headers, json={"name": "Orders"}),
        "create project",
    )
    architecture = _ok(
        client.post(
            f"/v1/projects/{project['id']}/architectures",
            headers=headers,
            json={"name": "orders-infra", "region": "us-east-1"},
        ),
        "create architecture",
    )
    return {
        "headers": headers,
        "slug": slug,
        "org": org,
        "project": project,
        "architecture": architecture,
    }


def _bind(client: httpx.Client, tenant: dict[str, Any]) -> dict[str, Any]:
    return _ok(
        client.post(
            f"/v1/architectures/{tenant['architecture']['id']}/git/repository",
            headers=tenant["headers"],
            json={"provider": "mock", "fullName": REPO, "branch": "main", "rootPath": "."},
        ),
        "bind repository",
    )


def _pull(client: httpx.Client, tenant: dict[str, Any], key: str) -> httpx.Response:
    return client.post(
        f"/v1/architectures/{tenant['architecture']['id']}/git/syncs",
        headers={**tenant["headers"], "Idempotency-Key": key},
        json={},
    )


def _wait(
    client: httpx.Client, tenant: dict[str, Any], sync_id: str, *, timeout: float = 90.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        body = _ok(
            client.get(f"/v1/orgs/{tenant['slug']}/git/syncs/{sync_id}", headers=tenant["headers"]),
            "read sync",
        )
        if body.get("status") in TERMINAL:
            return body
        time.sleep(0.5)
    raise SmokeError(f"sync {sync_id} did not finish: {body.get('status')}")


def _signed_push(client: httpx.Client, secret: str, tenant: dict[str, Any]) -> dict[str, Any]:
    payload = {
        "ref": "refs/heads/main",
        "after": "a" * 40,
        "repository": {"full_name": REPO},
        "installation": {"id": 1},
        "commits": [{"added": ["main.tf"], "modified": [], "removed": []}],
    }
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    response = client.post(
        "/v1/adapters/github/events",
        content=body,
        headers={
            "X-GitHub-Event": "push",
            "X-GitHub-Delivery": uuid.uuid4().hex,
            "X-Hub-Signature-256": signature,
            "Content-Type": "application/json",
        },
    )
    return _ok(response, "webhook")


def run(base_url: str, *, webhook_secret: str | None) -> None:  # noqa: PLR0912 - a linear smoke script
    with httpx.Client(base_url=base_url, timeout=120.0) as client:
        health = client.get("/health")
        if health.status_code != 200:  # noqa: PLR2004 - HTTP semantics
            raise SmokeError(f"/health -> {health.status_code}")
        tenant = _tenant(client)

        providers = _ok(client.get("/v1/git/sources", headers=tenant["headers"]), "sources")["providers"]
        if REPO not in providers.get("mock", []):
            raise SmokeError(f"the mock source does not serve {REPO}: {providers}")
        print(f"✓ sources: mock serves {REPO}")

        binding = _bind(client, tenant)
        if binding["fullName"] != REPO:
            raise SmokeError(f"bound {binding['fullName']!r}, expected {REPO!r}")
        print(f"✓ bound {binding['fullName']} (roots {binding['rootPaths']}, branches {binding['branches']})")

        key = uuid.uuid4().hex
        started = _pull(client, tenant, key)
        if started.status_code != 202:  # noqa: PLR2004 - HTTP semantics
            raise SmokeError(f"pull now -> {started.status_code}: {started.text[:500]}")
        sync_id = started.json()["id"]
        finished = _wait(client, tenant, sync_id)
        if finished["status"] != "succeeded":
            raise SmokeError(f"sync failed: {json.dumps(finished.get('report', {}).get('error'))[:600]}")
        report = finished["report"]
        if not (report.get("plan") or {}).get("summary"):
            raise SmokeError("the sync has no plan summary")
        if not (report.get("import") or {}).get("proposalId"):
            raise SmokeError("the sync imported no proposal")
        print(
            f"✓ sync {sync_id}: plan {report['plan']['summary']} · "
            f"proposal {(report.get('import') or {}).get('proposalId')} · verdict {finished.get('verdict')}"
        )

        comment = _ok(
            client.get(f"/v1/orgs/{tenant['slug']}/git/syncs/{sync_id}/comment", headers=tenant["headers"]),
            "read comment",
        )["markdown"]
        for needle in ("Octopoda", "**Plan**", "**Import**"):
            if needle not in comment:
                raise SmokeError(f"the comment is missing {needle!r}")
        print(f"✓ comment renders ({len(comment)} chars)")

        replay = _pull(client, tenant, key)
        if replay.status_code != 202:  # noqa: PLR2004
            raise SmokeError(f"replay -> {replay.status_code}")
        if replay.json()["id"] != sync_id:
            raise SmokeError("the same Idempotency-Key started a second sync")
        print("✓ replay returns the same sync")

        history = _ok(
            client.get(
                f"/v1/architectures/{tenant['architecture']['id']}/git/syncs",
                headers=tenant["headers"],
            ),
            "sync history",
        )
        if not history["data"]:
            raise SmokeError("the sync history is empty")
        pulls = _ok(
            client.get(f"/v1/orgs/{tenant['slug']}/git/pull-requests", headers=tenant["headers"]),
            "pull requests",
        )
        print(f"✓ history {len(history['data'])} sync(s) · pull requests {len(pulls['data'])}")

        if webhook_secret:
            outcome = _signed_push(client, webhook_secret, tenant)
            print(f"✓ webhook: {outcome.get('status')} (a github binding is required for a sync)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Git integration smoke test")
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument(
        "--webhook-secret",
        default=None,
        help="also post a signed push delivery (needs GITHUB_ENABLED and the same secret)",
    )
    args = parser.parse_args(argv)
    try:
        run(args.base_url.rstrip("/"), webhook_secret=args.webhook_secret)
    except SmokeError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:
        print(f"✗ the API is unreachable: {exc}", file=sys.stderr)
        return 1
    print("✓ git integration smoke passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

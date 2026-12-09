"""Release smoke test for the external-agent MCP surface.

Runs against a live API (``docker compose up`` or a tunnel) and proves the flow an agent uses:

1. dev sign-in, a throwaway org/project/architecture and a self-serve MCP token;
2. 401 without a credential; a legacy ``initialize`` handshake and a modern ``server/discover``;
3. the tool list (no apply tool) and the org-scoped ``list_architectures``;
4. read → validate → propose, with the graph unchanged after the proposal;
5. ``apply_changes`` is refused and the token is revoked (then 401).

    uv run python -m scripts.mcp_smoke
    uv run python -m scripts.mcp_smoke --base-url https://<tunnel-host>

Exit code 0 means every required check passed; 1 prints the failing check.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from typing import Any

import httpx

MODERN = "2026-07-28"
META_VERSION = "io.modelcontextprotocol/protocolVersion"
CACHE_TTL_MS = 300_000
OPS = [
    {
        "op": "component.add",
        "component": {
            "tempId": "b",
            "handle": "smoke-bucket",
            "kind": "aws_s3_bucket",
            "overrides": {"bucket": "smoke-bucket"},
        },
    }
]


class SmokeError(RuntimeError):
    pass


def _ok(response: httpx.Response, what: str) -> dict[str, Any]:
    if response.status_code >= 400:  # noqa: PLR2004 - HTTP semantics, not a domain threshold
        raise SmokeError(f"{what} -> {response.status_code}: {response.text[:800]}")
    return response.json()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _rpc(client: httpx.Client, token: str, method: str, params: dict[str, Any] | None = None) -> Any:
    response = client.post(
        "/v1/mcp",
        headers=_auth(token) | {"X-Octopoda-Client": "mcp-smoke"},
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
    )
    reply = _ok(response, f"MCP {method}")
    if "error" in reply:
        raise SmokeError(f"MCP {method} -> {reply['error']}")
    return reply["result"]


def _modern(
    client: httpx.Client,
    token: str,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    name: str | None = None,
) -> dict[str, Any]:
    headers = _auth(token) | {
        "X-Octopoda-Client": "mcp-smoke",
        "MCP-Protocol-Version": MODERN,
        "Mcp-Method": method,
    }
    if name is not None:
        headers["Mcp-Name"] = name
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": {"_meta": {META_VERSION: MODERN}, **(params or {})},
    }
    reply = _ok(client.post("/v1/mcp", headers=headers, json=payload), f"modern {method}")
    if "error" in reply:
        raise SmokeError(f"modern {method} -> {reply['error']}")
    return reply["result"]


def _call(client: httpx.Client, token: str, tool: str, **arguments: Any) -> dict[str, Any]:
    return _rpc(client, token, "tools/call", {"name": tool, "arguments": arguments})


def _text(result: dict[str, Any]) -> str:
    return json.dumps(result.get("structuredContent") or {}, indent=2)[:600]


def run(base_url: str) -> dict[str, Any]:  # noqa: PLR0912, PLR0915 - one linear walkthrough
    checks: list[str] = []
    suffix = uuid.uuid4().hex[:10]
    email = f"dev+mcp-smoke-{suffix}@octopoda.local"
    with httpx.Client(base_url=base_url.rstrip("/"), timeout=60.0) as client:
        _ok(client.get("/health"), "health")
        issued = _ok(client.post("/v1/auth/dev-token", json={"email": email}), "dev sign-in")
        user = issued["accessToken"]
        org = _ok(
            client.post(
                "/v1/orgs",
                json={"name": f"MCP smoke {suffix}", "slug": f"mcp-smoke-{suffix}"},
                headers=_auth(user),
            ),
            "create org",
        )["organization"]
        project = _ok(
            client.post(f"/v1/orgs/{org['slug']}/projects", json={"name": "Smoke"}, headers=_auth(user)),
            "create project",
        )
        architecture = _ok(
            client.post(
                f"/v1/projects/{project['id']}/architectures",
                json={"name": "orders-api", "region": "us-east-1"},
                headers=_auth(user),
            ),
            "create architecture",
        )
        created = _ok(
            client.post(
                f"/v1/orgs/{org['slug']}/tokens",
                json={"name": "mcp-smoke", "kind": "mcp"},
                headers=_auth(user),
            ),
            "create MCP token",
        )
        token = created["secret"]
        checks.append(f"token {created['tokenPrefix']}… scopes={created['scopes']}")

        unauthenticated = client.post("/v1/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        if unauthenticated.status_code != 401:  # noqa: PLR2004 - the refusal is the assertion
            raise SmokeError(f"unauthenticated tools/list returned {unauthenticated.status_code}")
        checks.append("401 without a token")

        initial = _rpc(client, token, "initialize", {"protocolVersion": "2025-06-18"})
        if initial["protocolVersion"] != "2025-06-18":
            raise SmokeError(f"legacy initialize negotiated {initial['protocolVersion']!r}")
        checks.append("legacy initialize (2025-06-18)")

        discovery = _modern(client, token, "server/discover")
        if discovery.get("resultType") != "complete" or MODERN not in discovery["supportedVersions"]:
            raise SmokeError(f"server/discover is not modern: {discovery}")
        checks.append(f"server/discover ({', '.join(discovery['supportedVersions'])})")

        modern_list = _modern(client, token, "tools/list")
        if modern_list.get("ttlMs") != CACHE_TTL_MS or modern_list.get("cacheScope") != "private":
            raise SmokeError(f"modern tools/list is missing caching hints: {modern_list.keys()}")
        listed = _rpc(client, token, "tools/list")["tools"]
        names = {tool["name"] for tool in listed}
        if "list_architectures" not in names or any("apply" in name for name in names):
            raise SmokeError(f"unexpected tool list: {sorted(names)}")
        if not listed[0]["_meta"]["securitySchemes"]:
            raise SmokeError("tools/list lost the per-tool security schemes")
        checks.append(f"{len(names)} tools, no apply tool; modern list carries cache hints")

        organizations = _call(client, token, "list_architectures")["structuredContent"]["organizations"]
        visible = {arc["architectureId"] for group in organizations for arc in group["architectures"]}
        if architecture["id"] not in visible:
            raise SmokeError(f"the new architecture is not listed: {visible}")
        checks.append("list_architectures returns the new architecture")

        graph = _call(client, token, "get_architecture", architectureId=architecture["id"])
        if graph.get("isError"):
            raise SmokeError(f"get_architecture failed: {_text(graph)}")
        revision = graph["structuredContent"]["revision"]
        checks.append(f"get_architecture (revision {revision})")

        valid = _call(
            client,
            token,
            "validate_changes",
            architectureId=architecture["id"],
            ops=OPS,
        )
        if not valid["structuredContent"].get("ok"):
            raise SmokeError(f"validate_changes failed: {_text(valid)}")
        checks.append("validate_changes is ok")

        proposal = _call(
            client,
            token,
            "propose_changes",
            architectureId=architecture["id"],
            title="Smoke: add a bucket",
            ops=OPS,
            baseRevision=revision,
        )
        if proposal.get("isError"):
            raise SmokeError(f"propose_changes failed: {_text(proposal)}")
        proposal_id = proposal["structuredContent"]["proposalId"]
        replay = _call(
            client,
            token,
            "propose_changes",
            architectureId=architecture["id"],
            title="Smoke: add a bucket",
            ops=OPS,
            baseRevision=revision,
        )
        if replay["structuredContent"].get("proposalId") != proposal_id or not replay.get("_meta", {}).get(
            "replayed"
        ):
            raise SmokeError(f"a proposal retry did not replay: {_text(replay)}")
        unchanged = _call(client, token, "get_architecture", architectureId=architecture["id"])
        if unchanged["structuredContent"]["revision"] != revision:
            raise SmokeError("the graph revision changed: MCP applied a change")
        checks.append(f"propose_changes -> {proposal_id}; retry replayed; graph unchanged")

        denied = _call(client, token, "apply_changes", architectureId=architecture["id"], ops=OPS)
        code = (denied.get("structuredContent") or {}).get("error", {}).get("code")
        if not denied.get("isError") or code != "OCTO_AGENT_403_TOOL_DENIED":
            raise SmokeError(f"apply_changes was not denied: {_text(denied)}")
        checks.append("apply_changes is denied")

        revoked = client.delete(f"/v1/orgs/{org['slug']}/tokens/{created['id']}", headers=_auth(user))
        if revoked.status_code != 204:  # noqa: PLR2004 - the status is the assertion
            raise SmokeError(f"revoke -> {revoked.status_code}: {revoked.text[:300]}")
        expired = client.post(
            "/v1/mcp",
            headers=_auth(token),
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        if expired.status_code != 401:  # noqa: PLR2004 - the refusal is the assertion
            raise SmokeError(f"a revoked token still works: {expired.status_code}")
        checks.append("revoked token -> 401")

        return {
            "ok": True,
            "baseUrl": base_url,
            "organization": org["slug"],
            "architecture": architecture["id"],
            "proposal": proposal_id,
            "checks": checks,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    try:
        summary = run(args.base_url)
    except (SmokeError, httpx.HTTPError) as exc:
        print(f"SMOKE FAILED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

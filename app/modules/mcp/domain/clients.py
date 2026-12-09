"""Client setup recipes for the MCP endpoint (pure data).

One catalog powers ``GET /v1/mcp/setup``, the studio "Connect an agent" panel and
``docs/mcp/*``. Snippets contain exactly two placeholders — ``{endpoint}`` and ``{token}`` — and
the API never fills ``{token}``: only the browser knows the one-time secret.

Adding a client is a data change here plus a docs page; the contract test checks both exist.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class Snippet:
    """A copyable step: shell command, JSON/TOML config, or a short checklist."""

    label: str
    language: str  # bash | json | toml | text
    code: str


@dataclass(frozen=True, slots=True)
class ClientRecipe:
    key: str
    name: str
    kind: str  # cli | ide | hosted
    auth: str  # token
    summary: str
    docs_path: str  # repository path: docs/mcp/<file>.md
    snippets: tuple[Snippet, ...] = field(default_factory=tuple)
    notes: tuple[str, ...] = field(default_factory=tuple)


#: Scope strings, with the plain-language copy the consent/settings screens show.
SCOPE_INFO: dict[str, tuple[str, str]] = {
    "arch:read": (
        "Read architectures",
        "Read graphs, the catalog, sync health and run side-effect-free validations.",
    ),
    "arch:propose": (
        "Propose changes",
        "Create proposals for a person to review. Nothing is applied by an agent.",
    ),
    "evidence:read": (
        "Read evidence",
        "Read findings and cost estimates, and run sandbox validation or scans.",
    ),
    "proofs:request": (
        "Request proofs",
        "Reserved for the proof lab; not available in this release.",
    ),
}

#: The scopes a new MCP token gets when the user does not narrow them.
DEFAULT_SETUP_SCOPES: tuple[str, ...] = ("arch:read", "arch:propose", "evidence:read")

CLIENTS: tuple[ClientRecipe, ...] = (
    ClientRecipe(
        key="claude-code",
        name="Claude Code",
        kind="cli",
        auth="token",
        summary="Anthropic's terminal agent. Add the server once, then use its tools in a session.",
        docs_path="docs/mcp/claude-code.md",
        snippets=(
            Snippet(
                label="Add the server",
                language="bash",
                code=(
                    "claude mcp add --transport http octopoda {endpoint} \\\n"
                    '  --header "Authorization: Bearer {token}"'
                ),
            ),
            Snippet(
                label="Or commit it for the whole project (.mcp.json)",
                language="json",
                code=(
                    '{\n  "mcpServers": {\n    "octopoda": {\n      "type": "http",\n'
                    '      "url": "{endpoint}",\n      "headers": {\n'
                    '        "Authorization": "Bearer {token}"\n      }\n    }\n  }\n}'
                ),
            ),
        ),
        notes=(
            "The default scope is local (your machine only); add --scope project to share it.",
            "Check the connection with `claude mcp list`, or run /mcp inside a session.",
        ),
    ),
    ClientRecipe(
        key="cursor",
        name="Cursor",
        kind="ide",
        auth="token",
        summary="Paste the server into Cursor's mcp.json; tools appear in agent mode.",
        docs_path="docs/mcp/cursor.md",
        snippets=(
            Snippet(
                label="~/.cursor/mcp.json (or .cursor/mcp.json)",
                language="json",
                code=(
                    '{\n  "mcpServers": {\n    "octopoda": {\n      "url": "{endpoint}",\n'
                    '      "headers": {\n        "Authorization": "Bearer {token}"\n      }\n'
                    "    }\n  }\n}"
                ),
            ),
        ),
        notes=(
            "Restart Cursor after editing the file; open Settings → MCP to confirm the tools.",
            "A project-level .cursor/mcp.json shares the setup with the repository.",
        ),
    ),
    ClientRecipe(
        key="vscode",
        name="VS Code (Copilot)",
        kind="ide",
        auth="token",
        summary="Workspace or user MCP configuration with a password prompt for the token.",
        docs_path="docs/mcp/vscode.md",
        snippets=(
            Snippet(
                label=".vscode/mcp.json",
                language="json",
                code=(
                    '{\n  "servers": {\n    "octopoda": {\n      "type": "http",\n'
                    '      "url": "{endpoint}",\n      "headers": {\n'
                    '        "Authorization": "Bearer ${input:octopoda-token}"\n      }\n    }\n  },\n'
                    '  "inputs": [\n    {\n      "type": "promptString",\n'
                    '      "id": "octopoda-token",\n      "description": "Octopoda MCP token",\n'
                    '      "password": true\n    }\n  ]\n}'
                ),
            ),
        ),
        notes=(
            "The input prompt keeps the secret out of the file; paste the token when prompted.",
            "Run “MCP: List Servers” and start the server, then use tools in agent mode.",
        ),
    ),
    ClientRecipe(
        key="opencode",
        name="opencode",
        kind="cli",
        auth="token",
        summary="Remote MCP server with a fixed bearer header (OAuth disabled for this connection).",
        docs_path="docs/mcp/opencode.md",
        snippets=(
            Snippet(
                label="Add the server",
                language="bash",
                code="opencode mcp add octopoda --url {endpoint}",
            ),
            Snippet(
                label="Add the header (opencode.json / opencode.jsonc)",
                language="json",
                code=(
                    '{\n  "$schema": "https://opencode.ai/config.json",\n  "mcp": {\n'
                    '    "servers": {\n      "octopoda": {\n        "type": "remote",\n'
                    '        "url": "{endpoint}",\n        "oauth": false,\n'
                    '        "headers": {\n          "Authorization": "Bearer {token}"\n'
                    "        }\n      }\n    }\n  }\n}"
                ),
            ),
        ),
        notes=(
            "If opencode reports `needs authentication`, add `oauth: false` so it uses the header.",
            "Verify with `opencode mcp list` (or /mcps in the app).",
        ),
    ),
    ClientRecipe(
        key="codex",
        name="Codex CLI",
        kind="cli",
        auth="token",
        summary="Configure the MCP server in ~/.codex/config.toml and pass the token by environment.",
        docs_path="docs/mcp/codex.md",
        snippets=(
            Snippet(
                label="~/.codex/config.toml",
                language="toml",
                code=(
                    '[mcp_servers.octopoda]\nurl = "{endpoint}"\nbearer_token_env_var = "OCTOPODA_MCP_TOKEN"'
                ),
            ),
            Snippet(
                label="Export the token in your shell",
                language="bash",
                code="export OCTOPODA_MCP_TOKEN={token}",
            ),
        ),
        notes=(
            "Check the field names against your Codex version's MCP documentation before sharing.",
            "Prefer the environment variable so the token never lands in the TOML file.",
        ),
    ),
    ClientRecipe(
        key="claude-web",
        name="Claude (web & desktop connector)",
        kind="hosted",
        auth="token",
        summary="Add a custom connector that sends a fixed Authorization header on every request.",
        docs_path="docs/mcp/claude-web.md",
        snippets=(
            Snippet(
                label="Connector settings",
                language="text",
                code=(
                    "Name: Octopoda\n"
                    "Remote MCP server URL: {endpoint}\n"
                    "Authentication: No sign in\n"
                    "Request headers: Authorization = Bearer {token}"
                ),
            ),
        ),
        notes=(
            "The URL must be public HTTPS on port 443 — use the tunnel runbook for local testing.",
            "On Team/Enterprise an owner adds the connector once; members then connect their account.",
            "Claude sends requests from Anthropic's cloud IP ranges, not from your machine.",
        ),
    ),
    ClientRecipe(
        key="inspector",
        name="MCP Inspector",
        kind="cli",
        auth="token",
        summary="The protocol debugger: connect, list tools and call one, see the raw JSON-RPC.",
        docs_path="docs/mcp/inspector.md",
        snippets=(
            Snippet(label="Start the inspector", language="bash", code="npx @modelcontextprotocol/inspector"),
            Snippet(
                label="Connection",
                language="text",
                code=("Transport: Streamable HTTP\nURL: {endpoint}\nHeader: Authorization = Bearer {token}"),
            ),
        ),
        notes=("Use this first when a client says “failed to connect”: it shows the exact error.",),
    ),
    ClientRecipe(
        key="curl",
        name="Any MCP client (HTTP)",
        kind="cli",
        auth="token",
        summary="The endpoint is plain Streamable HTTP + JSON-RPC; every client uses the same URL.",
        docs_path="docs/mcp/generic-http.md",
        snippets=(
            Snippet(
                label="Legacy tools/list",
                language="bash",
                code=(
                    "curl -s {endpoint} \\\n"
                    '  -H "Authorization: Bearer {token}" \\\n'
                    '  -H "Content-Type: application/json" \\\n'
                    '  -H "Accept: application/json, text/event-stream" \\\n'
                    '  -d \'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\''
                ),
            ),
            Snippet(
                label="Modern discovery (2026-07-28)",
                language="bash",
                code=(
                    "curl -s {endpoint} \\\n"
                    '  -H "Authorization: Bearer {token}" \\\n'
                    '  -H "Content-Type: application/json" \\\n'
                    '  -H "Accept: application/json, text/event-stream" \\\n'
                    '  -H "MCP-Protocol-Version: 2026-07-28" \\\n'
                    '  -H "Mcp-Method: server/discover" \\\n'
                    '  -d \'{"jsonrpc":"2.0","id":1,"method":"server/discover",'
                    '"params":{"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28"}}}\''
                ),
            ),
        ),
        notes=(
            "No custom SDK is required; any Streamable HTTP MCP client works with this URL + bearer.",
            "Every tool except list_architectures also needs an architectureId (arc_…) argument.",
        ),
    ),
)


__all__ = ["CLIENTS", "DEFAULT_SETUP_SCOPES", "SCOPE_INFO", "ClientRecipe", "Snippet"]

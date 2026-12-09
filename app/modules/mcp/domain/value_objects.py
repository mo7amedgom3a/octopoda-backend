"""MCP protocol vocabulary, tool scopes, local tools and stable errors (pure).

Two protocol eras share ``POST /v1/mcp``:

- **modern** (``2026-07-28``): stateless; every request carries its version in ``_meta`` and in
  ``MCP-Protocol-Version``/``Mcp-Method``/``Mcp-Name`` headers, and ``server/discover`` is
  mandatory;
- **legacy** (``2025-11-25`` and earlier): the client opens with ``initialize``.

``application/protocol.py`` implements the negotiation. This file only holds the vocabulary, so it
imports nothing from the application, web or database layers.
"""

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any

SERVER_NAME = "octopoda"
SERVER_VERSION = "0.2.0"

#: The stateless revision: per-request ``_meta`` + mirrored HTTP headers.
MODERN_PROTOCOL_VERSION = "2026-07-28"
#: Handshake revisions, newest first. A legacy ``initialize`` never negotiates a modern version.
LEGACY_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
#: Everything this server answers, newest first (``server/discover`` reports this list).
PROTOCOL_VERSIONS = (MODERN_PROTOCOL_VERSION, *LEGACY_PROTOCOL_VERSIONS)

ARCHITECTURE_ARGUMENT = "architectureId"

#: Cacheable results (``server/discover``, ``tools/list``, …) must carry both hints in 2026-07-28.
CACHE_TTL_MS = 300_000
CACHE_SCOPE_PRIVATE = "private"

#: ``_meta`` keys defined by the 2026-07-28 revision.
META_PROTOCOL_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

#: Exactly one required scope per tool (README "Tool contract"). People get scopes from their role.
TOOL_SCOPES: dict[str, str] = {
    "get_architecture": "arch:read",
    "query_components": "arch:read",
    "list_architectures": "arch:read",
    "list_kinds": "arch:read",
    "placement_options": "arch:read",
    "get_kind": "arch:read",
    "inspect_github_repository": "arch:read",
    "parse_dsl": "arch:read",
    "compile_dsl": "arch:read",
    "validate_changes": "arch:read",
    "get_blast_radius": "arch:read",
    "get_sync_health": "arch:read",
    "search_knowledge": "arch:read",
    "get_findings": "evidence:read",
    "get_estimate": "evidence:read",
    "get_proposal_impact": "evidence:read",
    "render_terraform": "arch:read",
    "sandbox_validate": "evidence:read",
    "sandbox_scan": "evidence:read",
    "propose_changes": "arch:propose",
    "terraform_plan_context": "arch:read",
    "check_terraform_spec": "arch:read",
    "verify_terraform_spec": "evidence:read",
    "save_terraform_plan": "arch:propose",  # a draft only: approving a plan is a person's API call
    "request_proof": "proofs:request",
}

#: Tools the MCP server answers itself: they are not scoped to one architecture, never touch the
#: shared agents tool layer, and need no ``architectureId``.
ORG_SCOPED_TOOLS: frozenset[str] = frozenset({"list_architectures"})


@dataclass(frozen=True, slots=True)
class LocalTool:
    """A tool implemented by the MCP module rather than the architecture-scoped tool layer."""

    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)


LIST_ARCHITECTURES = LocalTool(
    name="list_architectures",
    description=(
        "Architectures this connection can read, grouped by organization. Returns the "
        "architectureId (arc_…) that every architecture-scoped tool requires. Call this first "
        "when you do not already have an id."
    ),
    parameters={"type": "object", "properties": {}, "additionalProperties": False},
)

LOCAL_TOOLS: tuple[LocalTool, ...] = (LIST_ARCHITECTURES,)

INSTRUCTIONS = (
    "Octopoda is the system of record for this cloud architecture. Start with "
    "list_architectures to get the architectureId (arc_…); get_architecture returns the graph "
    "and the .octo DSL text. Plan a change, check it with compile_dsl or validate_changes, then "
    "call propose_changes. Proposals are reviewed and accepted by a person in the studio; there "
    "is no apply tool and no cloud access. Every architecture-scoped tool needs architectureId."
)


def security_schemes(tool: str) -> list[dict[str, Any]]:
    """Per-tool auth metadata (the MCP 2026-07-28 extension shape).

    The endpoint accepts bearer credentials only today (``oct_…`` tokens). The ``oauth2`` scheme
    is advertised so OAuth clients can discover the scopes later, when the authorization server
    lands; a static bearer header still satisfies every tool.
    """
    scope = TOOL_SCOPES.get(tool)
    return [{"type": "oauth2", "scopes": [scope] if scope else []}]


class RpcError(IntEnum):
    PARSE = -32700
    INVALID_REQUEST = -32600
    METHOD_NOT_FOUND = -32601
    INVALID_PARAMS = -32602
    INTERNAL = -32603
    #: Spec-defined (2026-07-28): mirrored HTTP headers disagree with the body or are missing.
    HEADER_MISMATCH = -32020
    #: Spec-defined (2026-07-28): the requested protocol version is not supported.
    UNSUPPORTED_VERSION = -32022
    #: Server-defined: forbidden scope, unknown architecture, rate limit, disabled tool.
    FORBIDDEN = -32001
    NOT_FOUND = -32002
    RATE_LIMITED = -32029
    DISABLED = -32003


__all__ = [
    "ARCHITECTURE_ARGUMENT",
    "CACHE_SCOPE_PRIVATE",
    "CACHE_TTL_MS",
    "INSTRUCTIONS",
    "LEGACY_PROTOCOL_VERSIONS",
    "LIST_ARCHITECTURES",
    "LOCAL_TOOLS",
    "META_CLIENT_CAPABILITIES",
    "META_CLIENT_INFO",
    "META_PROTOCOL_VERSION",
    "META_SERVER_INFO",
    "MODERN_PROTOCOL_VERSION",
    "ORG_SCOPED_TOOLS",
    "PROTOCOL_VERSIONS",
    "SERVER_NAME",
    "SERVER_VERSION",
    "TOOL_SCOPES",
    "LocalTool",
    "RpcError",
    "security_schemes",
]

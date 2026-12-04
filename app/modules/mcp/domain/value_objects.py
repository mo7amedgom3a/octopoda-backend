"""MCP protocol constants, tool scopes and stable errors (pure)."""

from enum import IntEnum

SERVER_NAME = "octopoda"
SERVER_VERSION = "0.1.0"
#: Newest first; we answer with the client's version when we support it.
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
ARCHITECTURE_ARGUMENT = "architectureId"

#: Exactly one required scope per tool (README "Tool contract"). People get scopes from their role.
TOOL_SCOPES: dict[str, str] = {
    "get_architecture": "arch:read",
    "query_components": "arch:read",
    "list_kinds": "arch:read",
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
    "request_proof": "proofs:request",
}

INSTRUCTIONS = (
    "Octopoda is the system of record for this cloud architecture. Read it with get_architecture "
    "(it includes the .octo DSL text), plan a change, check it with compile_dsl or validate_changes, "
    "then call propose_changes. Proposals are reviewed and accepted by a person in the studio; "
    "there is no apply tool and no cloud access. Every tool needs the architectureId (arc_...)."
)


class RpcError(IntEnum):
    PARSE = -32700
    INVALID_REQUEST = -32600
    METHOD_NOT_FOUND = -32601
    INVALID_PARAMS = -32602
    INTERNAL = -32603
    #: Server-defined: forbidden scope, unknown architecture, rate limit, disabled tool.
    FORBIDDEN = -32001
    NOT_FOUND = -32002
    RATE_LIMITED = -32029
    DISABLED = -32003


__all__ = [
    "ARCHITECTURE_ARGUMENT",
    "INSTRUCTIONS",
    "PROTOCOL_VERSIONS",
    "SERVER_NAME",
    "SERVER_VERSION",
    "TOOL_SCOPES",
    "RpcError",
]

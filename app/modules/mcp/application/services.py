"""The MCP server: JSON-RPC 2.0 dispatch over the shared agent tool layer.

Methods: ``initialize``, ``ping``, ``tools/list``, ``tools/call`` and ``notifications/*`` (no
reply). Stateless: every request carries the bearer token, so any API replica can answer it.

Per call: rate limit → tool switch → ``architectureId`` resolved to the caller's actor (another
tenant's architecture is "not found") → the tool's single required scope → the tool layer (the
same allowlist, redaction and ``agents.tool_calls`` record as Octopoda's agents) → an
``mcp.tool_call`` audit entry. ``propose_changes`` creates a proposal with origin ``mcp``; a person
accepts it. There is no apply tool.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from app.core.ids import IdPrefix, encode
from app.modules.mcp.domain.value_objects import (
    ARCHITECTURE_ARGUMENT,
    INSTRUCTIONS,
    PROTOCOL_VERSIONS,
    SERVER_NAME,
    SERVER_VERSION,
    TOOL_SCOPES,
    RpcError,
)
from app.modules.mcp.ports.outbound import ArchitectureResolver, ArchitectureTarget, McpTool, ToolProvider
from app.shared.audit import AuditAction, AuditEntry, AuditOutcome, AuditTrail
from app.shared.authz import Principal, has_scope

MAX_TEXT_BYTES = 200_000
#: actor id → recent call timestamps (per process; a shared limiter can replace it later).
_WINDOWS: dict[str, deque[float]] = {}


class RpcFailureError(Exception):
    def __init__(self, code: RpcError, message: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


@dataclass(frozen=True, slots=True)
class McpSettings:
    disabled_tools: frozenset[str] = frozenset()
    calls_per_minute: int = 120


class McpService:
    def __init__(
        self,
        tools: ToolProvider,
        resolver: ArchitectureResolver,
        audit: AuditTrail,
        settings: McpSettings,
    ) -> None:
        self._tools = tools
        self._resolver = resolver
        self._audit = audit
        self._settings = settings

    # -- JSON-RPC -------------------------------------------------------------------------------

    async def handle(
        self, message: Any, principal: Principal, *, client: str | None
    ) -> dict[str, Any] | None:
        """One JSON-RPC message → its response (``None`` for a notification)."""
        if (
            not isinstance(message, dict)
            or message.get("jsonrpc") != "2.0"
            or not isinstance(message.get("method"), str)
        ):
            return _error(None, RpcError.INVALID_REQUEST, "Not a JSON-RPC 2.0 request")
        method: str = message["method"]
        request_id = message.get("id")
        if "id" not in message:  # notification: acknowledge silently
            return None
        params = message.get("params") or {}
        if not isinstance(params, dict):
            return _error(request_id, RpcError.INVALID_PARAMS, "params must be an object")
        try:
            if method == "initialize":
                result = self.initialize(params)
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.manifest(principal)}
            elif method == "tools/call":
                result = await self.call(principal, params, client=client or _client(params))
            else:
                raise RpcFailureError(RpcError.METHOD_NOT_FOUND, f"Unknown method {method!r}")
        except RpcFailureError as failure:
            return _error(request_id, failure.code, failure.message, failure.data)
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        requested = params.get("protocolVersion")
        version = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        }

    # -- tools ----------------------------------------------------------------------------------

    def manifest(self, principal: Principal | None) -> list[dict[str, Any]]:
        """Tools the caller may use (a token never sees tools outside its scopes)."""
        return [
            _describe(tool)
            for tool in self._tools.tools()
            if tool.name not in self._settings.disabled_tools
            and tool.name in TOOL_SCOPES
            and (principal is None or _may(principal, TOOL_SCOPES[tool.name]))
        ]

    async def call(
        self, principal: Principal, params: dict[str, Any], *, client: str | None
    ) -> dict[str, Any]:
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(name, str) or not isinstance(arguments, dict):
            raise RpcFailureError(
                RpcError.INVALID_PARAMS, "tools/call needs a tool name and an arguments object"
            )
        self._rate_limit(principal)
        if name in self._settings.disabled_tools:
            raise RpcFailureError(RpcError.DISABLED, f"Tool {name!r} is disabled on this server")
        arguments = dict(arguments)
        architecture = arguments.pop(ARCHITECTURE_ARGUMENT, None)
        if not isinstance(architecture, str) or not architecture:
            raise RpcFailureError(RpcError.INVALID_PARAMS, f"{ARCHITECTURE_ARGUMENT} (arc_…) is required")
        target = await self._resolver.resolve(architecture)
        if target is None:
            raise RpcFailureError(RpcError.NOT_FOUND, "Architecture not found")
        scope = TOOL_SCOPES.get(name)
        if scope is not None and not target.actor.has_scope(scope):
            await self._record(target, name, arguments, ok=False, denied=True, latency_ms=0, client=client)
            raise RpcFailureError(RpcError.FORBIDDEN, f"{name} requires the {scope} scope", {"scope": scope})
        outcome = await self._tools.call(target, name, arguments, client=client)
        await self._record(
            target,
            name,
            arguments,
            ok=outcome.ok,
            denied=outcome.denied,
            latency_ms=outcome.latency_ms,
            client=client,
        )
        text = json.dumps(outcome.result, default=str, ensure_ascii=False)
        if len(text.encode()) > MAX_TEXT_BYTES:
            text = text[: MAX_TEXT_BYTES // 2] + "… (truncated)"
        return {
            "content": [{"type": "text", "text": text}],
            "structuredContent": outcome.result,
            "isError": not outcome.ok,
            "_meta": {"toolCallId": encode(IdPrefix.TOOL_CALL, outcome.tool_call_id)},
        }

    # -- helpers --------------------------------------------------------------------------------

    def _rate_limit(self, principal: Principal) -> None:
        limit = self._settings.calls_per_minute
        if limit <= 0:
            return
        now = time.monotonic()
        window = _WINDOWS.setdefault(f"{principal.actor.type}:{principal.actor.id}", deque())
        while window and now - window[0] > 60:  # noqa: PLR2004 - a one-minute window
            window.popleft()
        if len(window) >= limit:
            raise RpcFailureError(
                RpcError.RATE_LIMITED,
                "Too many tool calls; slow down",
                {"retryAfterSeconds": max(1, int(60 - (now - window[0])))},
            )
        window.append(now)

    async def _record(
        self,
        target: ArchitectureTarget,
        name: str,
        arguments: dict[str, Any],
        *,
        ok: bool,
        denied: bool,
        latency_ms: int,
        client: str | None,
    ) -> None:
        await self._audit.record(
            AuditEntry(
                org_id=target.org_id,
                actor=target.actor.actor,
                action=AuditAction.MCP_TOOL_CALL,
                subject_type="mcp_tool",
                subject_id=name[:64],
                outcome=AuditOutcome.DENIED
                if denied
                else (AuditOutcome.SUCCESS if ok else AuditOutcome.FAILURE),
                project_id=target.project_id,
                architecture_id=target.architecture_id,
                detail={
                    "client": client,
                    "argsHash": hashlib.sha256(
                        json.dumps(arguments, sort_keys=True, default=str).encode()
                    ).hexdigest()[:16],
                    "latencyMs": latency_ms,
                },
            )
        )


def _describe(tool: McpTool) -> dict[str, Any]:
    schema = json.loads(json.dumps(tool.parameters))
    schema.setdefault("properties", {})
    schema["properties"] = {
        ARCHITECTURE_ARGUMENT: {"type": "string", "description": "Architecture id (arc_…)"},
        **schema["properties"],
    }
    schema["required"] = [ARCHITECTURE_ARGUMENT, *schema.get("required", [])]
    return {
        "name": tool.name,
        "title": tool.name.replace("_", " ").capitalize(),
        "description": tool.description,
        "inputSchema": schema,
        "annotations": {
            "readOnlyHint": not tool.writes,
            "destructiveHint": False,
            "idempotentHint": not tool.writes,
            "openWorldHint": False,
        },
    }


def _may(principal: Principal, scope: str) -> bool:
    """A person's scopes come from their role per org, resolved at call time: show everything."""
    if principal.token_id is None:
        return True
    return has_scope(principal.scopes, scope)


def _client(params: dict[str, Any]) -> str | None:
    meta = params.get("_meta") or {}
    value = meta.get("client") if isinstance(meta, dict) else None
    return str(value)[:64] if value else None


def _error(
    request_id: Any, code: RpcError, message: str, data: dict[str, Any] | None = None
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": int(code), "message": message}
    if data:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


__all__ = ["McpService", "McpSettings", "RpcFailureError"]

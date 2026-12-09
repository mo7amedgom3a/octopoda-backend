"""The MCP server: JSON-RPC 2.0 dispatch over the shared agent tool layer.

Two protocol eras share the endpoint (see ``application/protocol.py``): legacy ``initialize``
handshakes and the stateless ``2026-07-28`` revision (``server/discover`` + per-request ``_meta``).
Either way the server is stateless: every request carries the bearer token, so any API replica can
answer it.

Per call: rate limit → tool switch → ``architectureId`` resolved to the caller's actor (another
tenant's architecture is "not found") → the tool's single required scope → the tool layer (the
same allowlist, redaction and ``agents.tool_calls`` record as Octopoda's agents) → an
``mcp.tool_call`` audit entry. ``list_architectures`` is answered here because it is not scoped to
one architecture. ``propose_changes`` creates a proposal with origin ``mcp``; a person accepts it.
There is no apply tool.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from typing import Any

from app.core.ids import IdPrefix, encode
from app.modules.mcp.application.protocol import ProtocolContext
from app.modules.mcp.application.rate_limit import MemoryRateLimiter, RateLimiter
from app.modules.mcp.domain.value_objects import (
    ARCHITECTURE_ARGUMENT,
    CACHE_SCOPE_PRIVATE,
    CACHE_TTL_MS,
    INSTRUCTIONS,
    LEGACY_PROTOCOL_VERSIONS,
    LOCAL_TOOLS,
    ORG_SCOPED_TOOLS,
    SERVER_NAME,
    SERVER_VERSION,
    TOOL_SCOPES,
    RpcError,
    security_schemes,
)
from app.modules.mcp.ports.outbound import (
    ArchitectureCatalog,
    ArchitectureResolver,
    ArchitectureTarget,
    ProposalCache,
    ToolProvider,
)
from app.shared.audit import AuditAction, AuditEntry, AuditOutcome, AuditTrail
from app.shared.authz import Principal, has_scope
from app.shared.vocabulary import ActorRef

MAX_TEXT_BYTES = 200_000
#: Scope prefix for the idempotency store (``core.idempotency_keys``).
PROPOSAL_SCOPE = "mcp:propose_changes"
RETRY_WINDOW_HOURS = 1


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
    def __init__(  # noqa: PLR0917 - one dependency per capability, all required
        self,
        tools: ToolProvider,
        resolver: ArchitectureResolver,
        catalog: ArchitectureCatalog,
        audit: AuditTrail,
        settings: McpSettings,
        proposals: ProposalCache | None = None,
        limiter: RateLimiter | None = None,
    ) -> None:
        self._tools = tools
        self._resolver = resolver
        self._catalog = catalog
        self._audit = audit
        self._settings = settings
        self._proposals = proposals
        self._limiter = limiter or MemoryRateLimiter()

    # -- JSON-RPC -------------------------------------------------------------------------------

    async def handle(
        self,
        message: Any,
        principal: Principal,
        *,
        client: str | None,
        protocol: ProtocolContext,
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
            if method == "server/discover":
                result = protocol.discovery()
            elif method == "initialize":
                result = self.initialize(params)
            elif method == "tools/list":
                result = {"tools": self.manifest(principal)}
                if protocol.modern:
                    # 2026-07-28 requires both hints on cacheable results; the list is per token.
                    result["ttlMs"] = CACHE_TTL_MS
                    result["cacheScope"] = CACHE_SCOPE_PRIVATE
            elif method == "tools/call":
                result = await self.call(
                    principal, params, client=protocol.client or client or _client(params)
                )
            elif method == "ping" and not protocol.modern:
                result = {}
            else:
                raise RpcFailureError(RpcError.METHOD_NOT_FOUND, f"Unknown method {method!r}")
        except RpcFailureError as failure:
            return _error(request_id, failure.code, failure.message, failure.data)
        return {"jsonrpc": "2.0", "id": request_id, "result": protocol.result(result)}

    def initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        """Legacy handshake: never negotiate a modern version into a handshake client."""
        requested = params.get("protocolVersion")
        version = requested if requested in LEGACY_PROTOCOL_VERSIONS else LEGACY_PROTOCOL_VERSIONS[0]
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        }

    # -- tools ----------------------------------------------------------------------------------

    def manifest(self, principal: Principal | None) -> list[dict[str, Any]]:
        """Tools the caller may use, in a deterministic order (scope-filtered)."""
        tools: list[dict[str, Any]] = []
        for tool in self._tools.tools():
            if self._available(principal, tool.name):
                tools.append(_describe(tool.name, tool.description, tool.parameters, writes=tool.writes))
        for local in LOCAL_TOOLS:
            if self._available(principal, local.name):
                tools.append(_describe(local.name, local.description, local.parameters, writes=False))
        return sorted(tools, key=lambda tool: tool["name"])

    async def call(
        self, principal: Principal, params: dict[str, Any], *, client: str | None
    ) -> dict[str, Any]:
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(name, str) or not isinstance(arguments, dict):
            raise RpcFailureError(
                RpcError.INVALID_PARAMS, "tools/call needs a tool name and an arguments object"
            )
        await self._rate_limit(principal)
        if name in self._settings.disabled_tools:
            raise RpcFailureError(RpcError.DISABLED, f"Tool {name!r} is disabled on this server")
        if name in principal.disabled_tools:
            raise RpcFailureError(RpcError.DISABLED, f"Tool {name!r} is disabled on this token")
        arguments = dict(arguments)
        if name in ORG_SCOPED_TOOLS:
            return await self._call_org_scoped(principal, name, arguments, client=client)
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
        proposal_key = _proposal_key(principal, target, arguments) if name == "propose_changes" else None
        if proposal_key is not None and self._proposals is not None:
            replayed = await self._proposals.get(target.org_id, proposal_key)
            if replayed is not None:
                await self._record(
                    target, name, arguments, ok=True, denied=False, latency_ms=0, client=client
                )
                return _tool_payload(replayed, ok=True, replayed=True)
        outcome = await self._tools.call(target, name, arguments, client=client)
        if proposal_key is not None and outcome.ok and self._proposals is not None:
            await self._proposals.put(
                target.org_id,
                proposal_key,
                request_hash=proposal_key,
                response=outcome.result,
            )
        await self._record(
            target,
            name,
            arguments,
            ok=outcome.ok,
            denied=outcome.denied,
            latency_ms=outcome.latency_ms,
            client=client,
        )
        return _tool_payload(outcome.result, ok=outcome.ok, tool_call_id=outcome.tool_call_id)

    async def _call_org_scoped(
        self, principal: Principal, name: str, arguments: dict[str, Any], *, client: str | None
    ) -> dict[str, Any]:
        """Tools that live outside one architecture (today: ``list_architectures``)."""
        if arguments:
            raise RpcFailureError(RpcError.INVALID_PARAMS, f"{name} takes no arguments")
        scope = TOOL_SCOPES[name]
        if principal.token_id is not None and not has_scope(principal.scopes, scope):
            await self._record_org(
                principal.token_org_id,
                principal.actor,
                name,
                arguments,
                ok=False,
                denied=True,
                latency_ms=0,
                client=client,
            )
            raise RpcFailureError(RpcError.FORBIDDEN, f"{name} requires the {scope} scope", {"scope": scope})
        started = time.perf_counter()
        listings = await self._catalog.list_visible(principal)
        latency_ms = int((time.perf_counter() - started) * 1000)
        payload = {
            "organizations": [
                {
                    "organizationId": encode(IdPrefix.ORGANIZATION, listing.org_id),
                    "slug": listing.slug,
                    "name": listing.name,
                    "architectures": [
                        {
                            "architectureId": architecture.architecture_id,
                            "name": architecture.name,
                            "projectId": architecture.project_id,
                            "projectName": architecture.project_name,
                            "region": architecture.region,
                            "environment": architecture.environment,
                        }
                        for architecture in listing.architectures
                    ],
                }
                for listing in listings
            ]
        }
        for listing in listings:
            await self._record_org(
                listing.org_id,
                principal.actor,
                name,
                arguments,
                ok=True,
                denied=False,
                latency_ms=latency_ms,
                client=client,
            )
        return _tool_payload(payload, ok=True)

    # -- helpers --------------------------------------------------------------------------------

    def _offered(self, name: str) -> bool:
        return name not in self._settings.disabled_tools and name in TOOL_SCOPES

    def _available(self, principal: Principal | None, name: str) -> bool:
        if not self._offered(name):
            return False
        if principal is None:
            return True
        return name not in principal.disabled_tools and _may(principal, TOOL_SCOPES[name])

    async def _rate_limit(self, principal: Principal) -> None:
        limit = self._settings.calls_per_minute
        if limit <= 0:
            return
        retry_after = await self._limiter.retry_after(f"{principal.actor.type}:{principal.actor.id}", limit)
        if retry_after is not None:
            raise RpcFailureError(
                RpcError.RATE_LIMITED,
                "Too many tool calls; slow down",
                {"retryAfterSeconds": retry_after},
            )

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
                outcome=_outcome(ok=ok, denied=denied),
                project_id=target.project_id,
                architecture_id=target.architecture_id,
                detail=_detail(arguments, client=client, latency_ms=latency_ms),
            )
        )

    async def _record_org(
        self,
        org_id: Any,
        actor: ActorRef,
        name: str,
        arguments: dict[str, Any],
        *,
        ok: bool,
        denied: bool,
        latency_ms: int,
        client: str | None,
    ) -> None:
        if org_id is None:
            return
        await self._audit.record(
            AuditEntry(
                org_id=org_id,
                actor=actor,
                action=AuditAction.MCP_TOOL_CALL,
                subject_type="mcp_tool",
                subject_id=name[:64],
                outcome=_outcome(ok=ok, denied=denied),
                detail=_detail(arguments, client=client, latency_ms=latency_ms),
            )
        )


def _tool_payload(
    result: dict[str, Any],
    *,
    ok: bool,
    tool_call_id: Any | None = None,
    replayed: bool = False,
) -> dict[str, Any]:
    text = json.dumps(result, default=str, ensure_ascii=False)
    if len(text.encode()) > MAX_TEXT_BYTES:
        text = text[: MAX_TEXT_BYTES // 2] + "… (truncated)"
    payload: dict[str, Any] = {
        "content": [{"type": "text", "text": text}],
        "structuredContent": result,
        "isError": not ok,
    }
    if tool_call_id is not None:
        payload["_meta"] = {"toolCallId": encode(IdPrefix.TOOL_CALL, tool_call_id)}
    if replayed:
        payload.setdefault("_meta", {})["replayed"] = True
    return payload


def _describe(name: str, description: str, parameters: dict[str, Any], *, writes: bool) -> dict[str, Any]:
    schema = json.loads(json.dumps(parameters))
    if name not in ORG_SCOPED_TOOLS:
        schema.setdefault("properties", {})
        schema["properties"] = {
            ARCHITECTURE_ARGUMENT: {"type": "string", "description": "Architecture id (arc_…)"},
            **schema["properties"],
        }
        schema["required"] = [ARCHITECTURE_ARGUMENT, *schema.get("required", [])]
    tool_name = name.replace("_", " ")
    return {
        "name": name,
        "title": tool_name[:1].upper() + tool_name[1:],
        "description": description,
        "inputSchema": schema,
        "annotations": {
            "readOnlyHint": not writes,
            "destructiveHint": False,
            "idempotentHint": not writes,
            "openWorldHint": False,
        },
        "_meta": {"securitySchemes": security_schemes(name)},
    }


def _may(principal: Principal, scope: str) -> bool:
    """A person's scopes come from their role per org, resolved at call time: show everything."""
    if principal.token_id is None:
        return True
    return has_scope(principal.scopes, scope)


def _outcome(*, ok: bool, denied: bool) -> AuditOutcome:
    if denied:
        return AuditOutcome.DENIED
    return AuditOutcome.SUCCESS if ok else AuditOutcome.FAILURE


def _detail(arguments: dict[str, Any], *, client: str | None, latency_ms: int) -> dict[str, Any]:
    return {
        "client": client,
        "argsHash": hashlib.sha256(json.dumps(arguments, sort_keys=True, default=str).encode()).hexdigest()[
            :16
        ],
        "latencyMs": latency_ms,
    }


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


def _proposal_key(principal: Principal, target: ArchitectureTarget, arguments: dict[str, Any]) -> str:
    """A stable key for one logical proposal: same actor, graph base, title and ops.

    The idempotency store keeps it for an hour, so a transport retry (or a model retrying the call)
    returns the first proposal instead of creating a second one. A deliberate identical proposal
    after the window is a new intent and creates a new proposal.
    """
    payload = json.dumps(
        {
            "actor": principal.actor.id,
            "architecture": str(target.architecture_id),
            "title": arguments.get("title"),
            "baseRevision": arguments.get("baseRevision"),
            "ops": arguments.get("ops"),
        },
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


__all__ = ["PROPOSAL_SCOPE", "McpService", "McpSettings", "RpcFailureError"]

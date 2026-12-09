"""MCP over Streamable HTTP: ``POST /v1/mcp`` (JSON-RPC 2.0, single or legacy batch, JSON responses).

Clients connect with the URL and a bearer token, e.g.::

    claude mcp add --transport http octopoda https://<host>/v1/mcp \\
        --header "Authorization: Bearer oct_…"

The server is stateless (no ``Mcp-Session-Id``, no server-initiated stream); ``GET`` returns 405 as
the spec allows. Two protocol eras are served: the stateless ``2026-07-28`` revision (per-request
``_meta`` plus ``MCP-Protocol-Version``/``Mcp-Method``/``Mcp-Name`` headers, ``server/discover``)
and legacy ``initialize`` handshakes (up to ``2025-11-25``). ``GET /v1/mcp/tools`` is a plain
manifest for docs and the settings page.
"""

import json
from typing import Annotated, Any

from fastapi import APIRouter, Header, Request, Response, status
from fastapi.responses import JSONResponse

from app.api.deps import AppSettings, McpServiceDep, PrincipalDep
from app.core.db.unit_of_work import WriteSession
from app.modules.mcp.api import schemas
from app.modules.mcp.application.protocol import ProtocolContext, ProtocolError
from app.modules.mcp.application.setup import mcp_endpoint_url
from app.modules.mcp.domain.clients import CLIENTS, DEFAULT_SETUP_SCOPES, SCOPE_INFO
from app.modules.mcp.domain.value_objects import (
    MODERN_PROTOCOL_VERSION,
    PROTOCOL_VERSIONS,
    SERVER_NAME,
    SERVER_VERSION,
    RpcError,
)

router = APIRouter(tags=["mcp"])
MAX_BODY = 1_000_000
MAX_BATCH = 20


@router.post(
    "/mcp",
    summary="MCP endpoint (JSON-RPC 2.0): server/discover, initialize, tools/list, tools/call",
    response_model=None,
)
async def mcp_endpoint(  # noqa: PLR0911, PLR0917 - a protocol parser with one exit per case
    request: Request,
    principal: PrincipalDep,
    service: McpServiceDep,
    session: WriteSession,
    settings: AppSettings,
    client: Annotated[str | None, Header(alias="X-Octopoda-Client", max_length=64)] = None,
) -> Response:
    origin = request.headers.get("origin")
    if origin is not None and not _origin_allowed(origin, settings.cors_origins):
        return _rpc(
            _error(None, RpcError.INVALID_REQUEST, "Origin is not allowed"), status.HTTP_403_FORBIDDEN
        )
    raw = await request.body()
    if len(raw) > MAX_BODY:
        return _rpc(
            _error(None, RpcError.INVALID_REQUEST, "Request too large"),
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
        )
    try:
        payload: Any = json.loads(raw)
    except ValueError:
        return _rpc(_error(None, RpcError.PARSE, "Body is not JSON"), status.HTTP_400_BAD_REQUEST)
    agent = client or _user_agent(request)
    version_header = _header(request, "mcp-protocol-version")
    if isinstance(payload, list):
        if version_header == MODERN_PROTOCOL_VERSION:
            return _rpc(
                _error(None, RpcError.INVALID_REQUEST, "Batches are not supported in 2026-07-28"),
                status.HTTP_400_BAD_REQUEST,
            )
        if not payload or len(payload) > MAX_BATCH:
            return _rpc(_error(None, RpcError.INVALID_REQUEST, f"A batch holds 1..{MAX_BATCH} messages"), 400)
        replies = [
            reply
            for message in payload
            if (reply := await service.handle(message, principal, client=agent, protocol=_legacy(agent)))
        ]
        await session.commit()
        return _rpc(replies) if replies else Response(status_code=status.HTTP_202_ACCEPTED)
    try:
        protocol = ProtocolContext.for_message(
            payload,
            version_header=version_header,
            method_header=_header(request, "mcp-method"),
            name_header=_header(request, "mcp-name"),
            client_header=agent,
        )
    except ProtocolError as failure:
        return _rpc(
            _error(_request_id(payload), failure.code, failure.message, failure.data),
            failure.http_status,
        )
    reply = await service.handle(payload, principal, client=agent, protocol=protocol)
    await session.commit()  # tool-call records, audit and proposals
    if reply is None:
        return Response(status_code=status.HTTP_202_ACCEPTED)
    return _rpc(reply, _reply_status(reply, protocol))


@router.get("/mcp", summary="No server-initiated stream (stateless server)", include_in_schema=False)
async def mcp_stream() -> Response:
    return Response(status_code=status.HTTP_405_METHOD_NOT_ALLOWED, headers={"Allow": "POST"})


@router.get(
    "/mcp/tools",
    response_model=schemas.McpManifestOut,
    response_model_by_alias=True,
    summary="The MCP tool manifest the caller may use (no apply tool exists)",
)
async def mcp_manifest(principal: PrincipalDep, service: McpServiceDep) -> schemas.McpManifestOut:
    return schemas.McpManifestOut(
        server={"name": SERVER_NAME, "version": SERVER_VERSION},
        protocol_versions=list(PROTOCOL_VERSIONS),
        endpoint="/v1/mcp",
        tools=service.manifest(principal),
    )


@router.get(
    "/mcp/setup",
    response_model=schemas.McpSetupOut,
    response_model_by_alias=True,
    summary="How to connect a client: absolute endpoint, scopes and copyable setup snippets",
)
async def mcp_setup(
    request: Request,
    settings: AppSettings,
    principal: PrincipalDep,
    service: McpServiceDep,
) -> schemas.McpSetupOut:
    del principal  # authenticated for consistency; the payload carries no tenant data
    return schemas.McpSetupOut(
        server={"name": SERVER_NAME, "version": SERVER_VERSION},
        protocol_versions=list(PROTOCOL_VERSIONS),
        endpoint_url=mcp_endpoint_url(
            public_api_url=settings.public_api_url,
            api_prefix=settings.api_prefix,
            request_base_url=str(request.base_url),
        ),
        transport="streamable-http",
        auth_modes=["bearer"],
        scopes=[
            schemas.McpScopeOut(value=value, label=label, description=description)
            for value, (label, description) in SCOPE_INFO.items()
        ],
        default_scopes=list(DEFAULT_SETUP_SCOPES),
        clients=[
            schemas.McpClientOut(
                key=client.key,
                name=client.name,
                kind=client.kind,
                auth=client.auth,
                summary=client.summary,
                docs_path=client.docs_path,
                snippets=[
                    schemas.McpSnippetOut(label=snippet.label, language=snippet.language, code=snippet.code)
                    for snippet in client.snippets
                ],
                notes=list(client.notes),
            )
            for client in CLIENTS
        ],
    )


# --- helpers -----------------------------------------------------------------------------------


def _legacy(client: str | None) -> ProtocolContext:
    return ProtocolContext(version=None, modern=False, client=client)


def _request_id(payload: Any) -> Any:
    return payload.get("id") if isinstance(payload, dict) else None


def _reply_status(reply: dict[str, Any], protocol: ProtocolContext) -> int:
    error = reply.get("error")
    if not isinstance(error, dict):
        return status.HTTP_200_OK
    try:
        return protocol.http_status(RpcError(int(error.get("code") or 0)))
    except (TypeError, ValueError):  # an implementation-defined code: ordinary 200 JSON-RPC error
        return status.HTTP_200_OK


def _rpc(body: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status_code)


def _error(
    request_id: Any, code: RpcError, message: str, data: dict[str, Any] | None = None
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": int(code), "message": message}
    if data:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _header(request: Request, name: str) -> str | None:
    value = request.headers.get(name)
    return value.strip()[:256] if value else None


def _origin_allowed(origin: str, allowed: list[str]) -> bool:
    return "*" in allowed or origin in allowed


def _user_agent(request: Request) -> str | None:
    agent = request.headers.get("user-agent", "")
    return agent.split("/")[0].strip()[:64] or None

"""MCP over Streamable HTTP: ``POST /v1/mcp`` (JSON-RPC 2.0, single or batch, JSON responses).

Clients connect with the URL and a bearer token, e.g.::

    claude mcp add --transport http octopoda https://<host>/v1/mcp \\
        --header "Authorization: Bearer oct_…"

The server is stateless (no ``Mcp-Session-Id``, no server-initiated stream); ``GET`` returns 405 as
the spec allows. ``GET /v1/mcp/tools`` is a plain manifest for docs and the token settings page.
"""

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import McpServiceDep, PrincipalDep
from app.core.db.unit_of_work import get_write_session
from app.modules.mcp.api import schemas
from app.modules.mcp.domain.value_objects import PROTOCOL_VERSIONS, SERVER_NAME, SERVER_VERSION, RpcError

router = APIRouter(tags=["mcp"])
MAX_BODY = 1_000_000
MAX_BATCH = 20


@router.post(
    "/mcp",
    summary="MCP endpoint (JSON-RPC 2.0): initialize, ping, tools/list, tools/call",
    response_model=None,
)
async def mcp_endpoint(
    request: Request,
    principal: PrincipalDep,
    service: McpServiceDep,
    session: Annotated[AsyncSession, Depends(get_write_session)],
    client: Annotated[str | None, Header(alias="X-Octopoda-Client", max_length=64)] = None,
) -> Response:
    raw = await request.body()
    if len(raw) > MAX_BODY:
        return _rpc(
            _error(RpcError.INVALID_REQUEST, "Request too large"), status.HTTP_413_REQUEST_ENTITY_TOO_LARGE
        )
    try:
        payload: Any = json.loads(raw)
    except ValueError:
        return _rpc(_error(RpcError.PARSE, "Body is not JSON"), status.HTTP_400_BAD_REQUEST)
    agent = client or _user_agent(request)
    if isinstance(payload, list):
        if not payload or len(payload) > MAX_BATCH:
            return _rpc(_error(RpcError.INVALID_REQUEST, f"A batch holds 1..{MAX_BATCH} messages"), 400)
        replies = [
            reply for message in payload if (reply := await service.handle(message, principal, client=agent))
        ]
        await session.commit()
        return _rpc(replies) if replies else Response(status_code=status.HTTP_202_ACCEPTED)
    reply = await service.handle(payload, principal, client=agent)
    await session.commit()  # tool-call records, audit and proposals
    if reply is None:
        return Response(status_code=status.HTTP_202_ACCEPTED)
    return _rpc(reply)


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


def _rpc(body: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status_code)


def _error(code: RpcError, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": None, "error": {"code": int(code), "message": message}}


def _user_agent(request: Request) -> str | None:
    agent = request.headers.get("user-agent", "")
    return agent.split("/")[0].strip()[:64] or None

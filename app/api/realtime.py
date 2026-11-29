"""Realtime API: WebSocket tickets and the socket itself.

The routes live in ``app/api`` (the composition layer) because issuing a ticket is only safe *after*
the normal auth and tenancy chain, which needs the projects/identity services. The fan-out machinery
(relay, hub, ticket codec) stays in ``app/core``, which must not import a module.

Flow: ``POST /v1/ws/ticket {architecture}`` → 60 s signed ticket carrying the architectures the
socket may subscribe to → ``WS /v1/ws?ticket=…`` → ``hello``, then every outbox event for those
architectures, wrapped in the standard envelope.
"""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.api.deps import (
    AppSettings,
    IdentityServiceDep,
    PrincipalDep,
    ProjectsServiceDep,
    resolve_architecture_access,
)
from app.core.errors import ForbiddenError
from app.core.ids import IdPrefix, decode, encode
from app.core.realtime import tickets
from app.core.realtime.ws_manager import RealtimeHub, Session
from app.shared.authz import ActorContext, Role, Scope, role_at_least

router = APIRouter(tags=["realtime"])

#: Application close code for "your ticket is bad" (4000-4999 is the private range).
WS_UNAUTHORIZED = 4401


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class WsTicketIn(ApiModel):
    architecture: str = Field(min_length=1, max_length=64, description="Architecture public id (arc_…)")


class WsTicketOut(ApiModel):
    ticket: str
    architecture_id: str
    expires_at: str
    ttl_seconds: int


@router.post(
    "/ws/ticket",
    response_model=WsTicketOut,
    response_model_by_alias=True,
    summary="Mint a 60-second WebSocket ticket for one architecture (reader)",
)
async def create_ws_ticket(
    body: WsTicketIn,
    principal: PrincipalDep,
    identity: IdentityServiceDep,
    projects: ProjectsServiceDep,
    settings: AppSettings,
) -> WsTicketOut:
    resolved = await resolve_architecture_access(principal, identity, projects, body.architecture)
    _require_read(resolved.actor)
    token, expires_at = tickets.issue_ticket(
        settings,
        subject=resolved.actor.actor.id,
        org_id=resolved.actor.org_id,
        architectures=(resolved.architecture.id,),
        role=resolved.actor.role.value if resolved.actor.role is not None else None,
        scopes=tuple(sorted(resolved.actor.scopes)),
        token_id=resolved.actor.token_id,
    )
    return WsTicketOut(
        ticket=token,
        architecture_id=encode(IdPrefix.ARCHITECTURE, resolved.architecture.id),
        expires_at=expires_at.isoformat().replace("+00:00", "Z"),
        ttl_seconds=tickets.TICKET_TTL_SECONDS,
    )


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, ticket: Annotated[str, Query(min_length=1)]) -> None:
    settings = websocket.app.state.settings
    try:
        claims = tickets.verify_ticket(settings, ticket)
    except tickets.InvalidTicketError:
        await websocket.close(code=WS_UNAUTHORIZED)
        return

    hub: RealtimeHub | None = getattr(websocket.app.state, "hub", None)
    if hub is None:  # no lifespan (e.g. a bare TestClient): refuse rather than hang
        await websocket.close(code=status.WS_1011_INTERNAL_ERROR)
        return

    await websocket.accept()
    session = _SocketSession(websocket)
    allowed = set(claims.architectures)
    for architecture_id in allowed:
        await hub.subscribe(architecture_id, session)
    await websocket.send_json(
        {
            "type": "hello",
            "architectures": [
                encode(IdPrefix.ARCHITECTURE, architecture) for architecture in sorted(allowed)
            ],
            "expiresAt": claims.expires_at.isoformat().replace("+00:00", "Z"),
        }
    )

    try:
        while True:
            message = await websocket.receive_json()
            await _handle_client_message(websocket, hub, session, allowed, message)
    except WebSocketDisconnect:
        pass
    finally:
        await hub.unsubscribe_all(session)


# --- helpers ----------------------------------------------------------------------------------


class _SocketSession:
    """``RealtimeHub.Session`` over one Starlette socket."""

    def __init__(self, websocket: WebSocket) -> None:
        self._websocket = websocket

    async def send_text(self, text: str) -> None:
        await self._websocket.send_text(text)


async def _handle_client_message(
    websocket: WebSocket,
    hub: RealtimeHub,
    session: Session,
    allowed: set[UUID],
    message: Any,
) -> None:
    if not isinstance(message, dict):
        await websocket.send_json({"type": "error", "message": "expected a JSON object"})
        return
    kind: Literal["ping", "subscribe", "unsubscribe"] | str = str(message.get("type", ""))
    if kind == "ping":
        await websocket.send_json({"type": "pong"})
        return
    architecture_id = _architecture_of(message)
    if architecture_id is None:
        await websocket.send_json({"type": "error", "message": "unknown message type"})
        return
    if architecture_id not in allowed:
        await websocket.send_json(
            {"type": "error", "message": "this ticket does not cover that architecture"}
        )
        return
    if kind == "subscribe":
        await hub.subscribe(architecture_id, session)
    elif kind == "unsubscribe":
        await hub.unsubscribe(architecture_id, session)
    else:
        await websocket.send_json({"type": "error", "message": f"unknown type {kind!r}"})
        return
    await websocket.send_json({"type": "ack", "architectureId": str(architecture_id)})


def _architecture_of(message: dict[str, Any]) -> UUID | None:
    raw = message.get("architectureId")
    if not isinstance(raw, str):
        return None
    try:
        return decode(raw, IdPrefix.ARCHITECTURE)
    except ValueError:
        return None


def _require_read(actor: ActorContext) -> None:
    if actor.role is not None:
        if role_at_least(actor.role, Role.VIEWER):
            return
    elif actor.has_scope(Scope.ARCH_READ):
        return
    raise ForbiddenError("This action requires the viewer role or the arch:read scope")

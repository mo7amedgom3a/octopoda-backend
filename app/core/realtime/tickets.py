"""Short-lived WebSocket tickets.

The gateway lives in ``app/core``, which may not import a module, so the ticket carries everything a
socket needs to authorise itself: the org, the architectures it may subscribe to, the role/scopes and
whether the caller is an API token. Issued by ``POST /v1/ws/ticket`` *after* the normal auth and
tenancy chain (the ticket endpoint is in ``app/api``), valid for 60 seconds.
"""

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

import jwt

from app.core.config import Settings
from app.shared.clock import utcnow

TICKET_TTL_SECONDS = 60
TICKET_AUDIENCE = "octopoda-ws"
TICKET_ISSUER = "octopoda"
_ALGORITHM = "HS256"


class InvalidTicketError(Exception):
    """Missing, malformed, expired or wrong-purpose ticket."""


@dataclass(frozen=True, slots=True)
class TicketClaims:
    subject: str
    org_id: UUID
    architectures: tuple[UUID, ...]
    role: str | None
    scopes: tuple[str, ...]
    token_id: UUID | None
    expires_at: datetime


def issue_ticket(
    settings: Settings,
    *,
    subject: str,
    org_id: UUID,
    architectures: tuple[UUID, ...],
    role: str | None,
    scopes: tuple[str, ...],
    token_id: UUID | None,
) -> tuple[str, datetime]:
    now = utcnow()
    expires_at = now + timedelta(seconds=TICKET_TTL_SECONDS)
    claims = {
        "sub": subject,
        "iss": TICKET_ISSUER,
        "aud": TICKET_AUDIENCE,
        "iat": now,
        "exp": expires_at,
        "jti": secrets.token_hex(8),
        "typ": "ws",
        "org": str(org_id),
        "arc": [str(architecture) for architecture in architectures],
        "role": role,
        "scp": list(scopes),
        "tok": str(token_id) if token_id is not None else None,
    }
    return jwt.encode(claims, settings.jwt_secret(), algorithm=_ALGORITHM), expires_at


def verify_ticket(settings: Settings, token: str) -> TicketClaims:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret(),
            algorithms=[_ALGORITHM],
            audience=TICKET_AUDIENCE,
            issuer=TICKET_ISSUER,
            options={"require": ["exp", "iat", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidTicketError("Invalid or expired ticket") from exc
    if claims.get("typ") != "ws":
        raise InvalidTicketError("Not a WebSocket ticket")
    try:
        architectures = tuple(UUID(value) for value in claims.get("arc") or ())
        org_id = UUID(claims["org"])
        token_id = UUID(claims["tok"]) if claims.get("tok") else None
        expires_at = datetime.fromtimestamp(float(claims["exp"]), tz=utcnow().tzinfo)
    except (KeyError, TypeError, ValueError) as exc:
        raise InvalidTicketError("Malformed ticket") from exc
    return TicketClaims(
        subject=str(claims["sub"]),
        org_id=org_id,
        architectures=architectures,
        role=claims.get("role"),
        scopes=tuple(claims.get("scp") or ()),
        token_id=token_id,
        expires_at=expires_at,
    )

"""Signed, single-use state for the GitHub App installation round trip.

The App's Setup URL is public (GitHub redirects the browser to it), so it carries a short-lived
HS256 token instead of a session: whom the installation belongs to, and where the browser came from.
The ``jti`` is consumed once (``core.db.idempotency``) so a replayed callback cannot rebind.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import jwt

from app.core.errors import OctopodaError
from app.shared.clock import utcnow

STATE_TTL_SECONDS = 600
STATE_TYPE = "git_install"
STATE_AUDIENCE = "octopoda-git-install"


class InstallStateError(OctopodaError):
    status_code = 400
    code = "OCTO_GIT_400_INSTALL_STATE"


@dataclass(frozen=True, slots=True)
class InstallState:
    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    actor_id: str
    jti: str
    expires_at: datetime


class InstallStateSigner:
    """Mints and verifies the ``state`` query parameter of the App install URL."""

    def __init__(
        self, secret: str, *, issuer: str = "octopoda", ttl_seconds: int = STATE_TTL_SECONDS
    ) -> None:
        self._secret = secret
        self._issuer = issuer
        self._ttl = ttl_seconds

    def issue(
        self, *, org_id: UUID, project_id: UUID, architecture_id: UUID, actor_id: str
    ) -> tuple[str, datetime]:
        issued = utcnow()
        expires_at = issued + timedelta(seconds=self._ttl)
        claims: dict[str, Any] = {
            "iss": self._issuer,
            "aud": STATE_AUDIENCE,
            "typ": STATE_TYPE,
            "jti": secrets.token_urlsafe(12),
            "iat": issued,
            "exp": expires_at,
            "org": str(org_id),
            "prj": str(project_id),
            "arc": str(architecture_id),
            "sub": actor_id,
        }
        return jwt.encode(claims, self._secret, algorithm="HS256"), expires_at

    def verify(self, token: str) -> InstallState:
        try:
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=["HS256"],
                audience=STATE_AUDIENCE,
                issuer=self._issuer,
                options={"require": ["exp", "iat", "jti"]},
            )
        except jwt.PyJWTError as exc:
            raise InstallStateError("The install link is invalid or expired") from exc
        if claims.get("typ") != STATE_TYPE:
            raise InstallStateError("The install link is not for a repository connection")
        try:
            return InstallState(
                org_id=UUID(str(claims["org"])),
                project_id=UUID(str(claims["prj"])),
                architecture_id=UUID(str(claims["arc"])),
                actor_id=str(claims["sub"]),
                jti=str(claims["jti"]),
                expires_at=datetime.fromtimestamp(int(claims["exp"]), tz=utcnow().tzinfo),
            )
        except (KeyError, ValueError) as exc:
            raise InstallStateError("The install link is incomplete") from exc


__all__ = [
    "STATE_AUDIENCE",
    "STATE_TTL_SECONDS",
    "InstallState",
    "InstallStateError",
    "InstallStateSigner",
]

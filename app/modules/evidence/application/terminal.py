"""Short-lived terminal tickets for a live scan sandbox.

The scan runs on the execution node inside a real shell. The browser attaches to that same PTY
over WebSocket; the scan service token never leaves the backend, so the browser presents a
single-use Ed25519 ticket (the same ticket format the execution gateway verifies).
"""

from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any, Protocol
from urllib.parse import urlparse, urlunparse
from uuid import UUID

from app.core.config import Settings
from app.core.errors import ConflictError, OctopodaError
from app.core.ids import IdPrefix, encode
from app.modules.evidence.application.policy import ERROR_TERMINAL, ERROR_TERMINAL_BACKEND
from app.modules.evidence.domain.entities import Run
from app.modules.evidence.domain.value_objects import RunKind
from app.modules.evidence.ports.inbound import TerminalTicketDTO
from app.shared.authz import ActorContext
from app.shared.clock import utcnow

TERMINAL_PROTOCOL = "octopoda.terminal.v1"
TERMINAL_TICKET_TYPE = "terminal"


class TicketSigner(Protocol):
    """The execution module's Ed25519 signer, structurally typed."""

    @property
    def available(self) -> bool: ...

    def sign(self, claims: dict[str, Any]) -> str: ...


class ScanTerminalUnavailableError(OctopodaError):
    status_code = 503
    code = ERROR_TERMINAL


ScanTerminalTicket = TerminalTicketDTO
#: The ticket claim that makes the node drop the connection's input (``mode: "view"``).
VIEW_MODE = "view"


class ScanTerminalTicketService:
    """Mints a ticket scoped to one scan sandbox; the node enforces single use."""

    def __init__(self, *, signer: TicketSigner, settings: Settings) -> None:
        self._signer = signer
        self._settings = settings

    def issue(self, *, actor: ActorContext, run: Run) -> ScanTerminalTicket:
        self._require_live()
        if run.kind is not RunKind.SCAN:
            raise ConflictError("Only scan runs have a sandbox terminal", code=ERROR_TERMINAL_BACKEND)
        return self._mint(actor, org_id=run.org_id, run_id=run.id, mode=None)

    def issue_view(self, actor: ActorContext, *, org_id: UUID, run_id: UUID) -> ScanTerminalTicket:
        """A read-only ticket for a draft-verify sandbox (``SandboxViewPort``)."""
        self._require_live()
        return self._mint(actor, org_id=org_id, run_id=run_id, mode=VIEW_MODE)

    def _require_live(self) -> None:
        if self._settings.evidence_sandbox_backend != "http":
            raise ConflictError(
                "Live scan terminals are only available when scans run on the node sandbox",
                code=ERROR_TERMINAL_BACKEND,
            )
        if not self._signer.available:
            raise ScanTerminalUnavailableError("Terminal tickets are not configured on this deployment")

    def _mint(
        self, actor: ActorContext, *, org_id: UUID, run_id: UUID, mode: str | None
    ) -> ScanTerminalTicket:
        workspace_id = encode(IdPrefix.WORKSPACE, run_id)
        now = utcnow()
        ttl = max(5, self._settings.execution_ticket_ttl_seconds)
        expires_at = now + timedelta(seconds=ttl)
        claims: dict[str, Any] = {
            "iss": self._settings.auth_jwt_issuer,
            "aud": self._settings.execution_ticket_audience,
            "sub": actor.actor.id,
            "iat": now,
            "exp": expires_at,
            "jti": secrets.token_urlsafe(16),
            "typ": TERMINAL_TICKET_TYPE,
            "org": encode(IdPrefix.ORGANIZATION, org_id),
            "ws": workspace_id,
        }
        if mode:
            claims["mode"] = mode
        token = self._signer.sign(claims)
        path = f"/exec/v1/scans/{workspace_id}/terminal"
        base = self._public_base()
        return ScanTerminalTicket(
            ticket=token,
            workspace_id=workspace_id,
            path=path,
            url=f"{base}{path}" if base else None,
            protocol=TERMINAL_PROTOCOL,
            expires_at=expires_at,
            ttl_seconds=ttl,
        )

    def _public_base(self) -> str | None:
        """The browser-facing WebSocket origin: the gateway URL or the node scan URL."""
        if self._settings.execution_gateway_public_url:
            return self._settings.execution_gateway_public_url.rstrip("/")
        scan_url = self._settings.execution_scan_url
        if not scan_url:
            return None
        parsed = urlparse(scan_url)
        scheme = "wss" if parsed.scheme == "https" else "ws"
        return urlunparse((scheme, parsed.netloc, "", "", "", ""))


__all__ = [
    "TERMINAL_PROTOCOL",
    "VIEW_MODE",
    "ScanTerminalTicket",
    "ScanTerminalTicketService",
    "ScanTerminalUnavailableError",
]

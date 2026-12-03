"""Scan terminal tickets: claims, node path, and backend gating."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.core.config import Settings
from app.core.errors import ConflictError
from app.core.ids import IdPrefix, encode
from app.modules.evidence.application.terminal import (
    TERMINAL_PROTOCOL,
    ScanTerminalTicketService,
    ScanTerminalUnavailableError,
)
from app.modules.evidence.domain.value_objects import RunKind
from app.modules.execution.infrastructure.orchestrator import Ed25519TicketSigner


class FakeSigner:
    def __init__(self, available: bool = True) -> None:
        self.available = available
        self.claims: dict | None = None

    def sign(self, claims: dict) -> str:
        self.claims = claims
        return "signed-ticket"


def settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "environment": "test",
        "evidence_sandbox_backend": "http",
        "execution_scan_url": "http://52.87.151.111/exec/v1/scans",
        "execution_scan_token": "test-token-0123456789",
        "execution_gateway_public_url": None,
        "execution_ticket_ttl_seconds": 30,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def run() -> SimpleNamespace:
    return SimpleNamespace(id=uuid4(), org_id=uuid4(), kind=RunKind.SCAN)


def actor() -> SimpleNamespace:
    return SimpleNamespace(actor=SimpleNamespace(id="usr_test"))


def test_issues_a_ticket_for_the_derived_sandbox() -> None:
    signer = FakeSigner()
    service = ScanTerminalTicketService(signer=signer, settings=settings())
    scan = run()

    ticket = service.issue(actor=actor(), run=scan)  # type: ignore[arg-type]

    workspace = encode(IdPrefix.WORKSPACE, scan.id)
    assert ticket.workspace_id == workspace
    assert ticket.path == f"/exec/v1/scans/{workspace}/terminal"
    assert ticket.url == f"ws://52.87.151.111{ticket.path}"
    assert ticket.protocol == TERMINAL_PROTOCOL
    assert ticket.ticket == "signed-ticket"
    assert signer.claims is not None
    assert signer.claims["ws"] == workspace
    assert signer.claims["typ"] == "terminal"
    assert signer.claims["sub"] == "usr_test"
    assert signer.claims["org"] == encode(IdPrefix.ORGANIZATION, scan.org_id)


def test_gateway_public_url_wins_over_the_scan_url() -> None:
    service = ScanTerminalTicketService(
        signer=FakeSigner(),
        settings=settings(execution_gateway_public_url="wss://exec.example.com/"),
    )
    ticket = service.issue(actor=actor(), run=run())  # type: ignore[arg-type]
    assert ticket.url is not None
    assert ticket.url.startswith("wss://exec.example.com/exec/v1/scans/ws_")


def test_rejects_non_node_backed_scans() -> None:
    service = ScanTerminalTicketService(
        signer=FakeSigner(),
        settings=settings(evidence_sandbox_backend="local"),
    )
    with pytest.raises(ConflictError):
        service.issue(actor=actor(), run=run())  # type: ignore[arg-type]


def test_requires_a_signing_key() -> None:
    service = ScanTerminalTicketService(signer=FakeSigner(available=False), settings=settings())
    with pytest.raises(ScanTerminalUnavailableError):
        service.issue(actor=actor(), run=run())  # type: ignore[arg-type]


def test_signer_ed25519_round_trip() -> None:
    """The real execution signer's claims verify with the node's public key settings."""
    key = Ed25519PrivateKey.generate()
    settings_obj = settings(execution_ticket_private_key_path=None)
    signer = Ed25519TicketSigner(settings_obj)
    signer._key = key  # type: ignore[attr-defined]  # avoid writing a PEM to disk
    service = ScanTerminalTicketService(signer=signer, settings=settings_obj)
    ticket = service.issue(actor=actor(), run=run())  # type: ignore[arg-type]

    claims = jwt.decode(
        ticket.ticket,
        key.public_key(),
        algorithms=["EdDSA"],
        audience=settings_obj.execution_ticket_audience,
        issuer=settings_obj.auth_jwt_issuer,
    )
    assert claims["ws"] == ticket.workspace_id
    assert claims["typ"] == "terminal"


def test_a_view_ticket_is_read_only_and_names_the_draft_sandbox() -> None:
    signer = FakeSigner()
    service = ScanTerminalTicketService(signer=signer, settings=settings())
    org_id, run_id = uuid4(), uuid4()

    ticket = service.issue_view(actor(), org_id=org_id, run_id=run_id)  # type: ignore[arg-type]

    workspace = encode(IdPrefix.WORKSPACE, run_id)
    assert ticket.workspace_id == workspace
    assert ticket.path == f"/exec/v1/scans/{workspace}/terminal"
    assert signer.claims is not None
    assert signer.claims["mode"] == "view"
    assert signer.claims["org"] == encode(IdPrefix.ORGANIZATION, org_id)


def test_a_scan_ticket_has_no_view_mode() -> None:
    signer = FakeSigner()
    ScanTerminalTicketService(signer=signer, settings=settings()).issue(actor=actor(), run=run())  # type: ignore[arg-type]
    assert signer.claims is not None
    assert "mode" not in signer.claims


def test_view_tickets_need_the_node_sandbox() -> None:
    service = ScanTerminalTicketService(
        signer=FakeSigner(), settings=settings(evidence_sandbox_backend="execution")
    )
    with pytest.raises(ConflictError):
        service.issue_view(actor(), org_id=uuid4(), run_id=uuid4())  # type: ignore[arg-type]

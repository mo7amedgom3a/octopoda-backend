"""WebSocket tickets: signed, single-purpose, 60 seconds."""

from datetime import timedelta
from uuid import uuid4

import jwt
import pytest

from app.core.config import Settings
from app.core.realtime import tickets
from app.core.realtime.tickets import InvalidTicketError
from app.shared.clock import utcnow

SETTINGS = Settings(environment="test")


def _ticket(**overrides: object) -> str:
    org_id = uuid4()
    token, _ = tickets.issue_ticket(
        SETTINGS,
        subject="usr_01M8KR8G5SE62RMRX0X5ZCNAD1",
        org_id=org_id,
        architectures=(uuid4(), overrides.pop("architecture", uuid4())),
        role="engineer",
        scopes=("arch:read", "arch:write"),
        token_id=None,
    )
    return token


def test_round_trip_carries_org_architectures_and_scopes() -> None:
    org_id = uuid4()
    architecture = uuid4()
    token, expires_at = tickets.issue_ticket(
        SETTINGS,
        subject="usr_01M8KR8G5SE62RMRX0X5ZCNAD1",
        org_id=org_id,
        architectures=(architecture,),
        role="viewer",
        scopes=("arch:read",),
        token_id=None,
    )

    claims = tickets.verify_ticket(SETTINGS, token)

    assert claims.org_id == org_id
    assert claims.architectures == (architecture,)
    assert claims.role == "viewer"
    assert claims.scopes == ("arch:read",)
    assert claims.expires_at >= expires_at - timedelta(seconds=1)


def test_expired_ticket_is_rejected() -> None:
    now = utcnow()
    expired = jwt.encode(
        {
            "sub": "usr_x",
            "iss": tickets.TICKET_ISSUER,
            "aud": tickets.TICKET_AUDIENCE,
            "iat": now - timedelta(minutes=5),
            "exp": now - timedelta(minutes=1),
            "typ": "ws",
            "org": str(uuid4()),
            "arc": [str(uuid4())],
        },
        SETTINGS.jwt_secret(),
        algorithm="HS256",
    )
    with pytest.raises(InvalidTicketError):
        tickets.verify_ticket(SETTINGS, expired)


def test_a_non_ticket_token_is_rejected() -> None:
    now = utcnow()
    access = jwt.encode(
        {
            "sub": "usr_x",
            "iss": tickets.TICKET_ISSUER,
            "aud": tickets.TICKET_AUDIENCE,
            "iat": now,
            "exp": now + timedelta(minutes=5),
            "typ": "access",
            "org": str(uuid4()),
            "arc": [],
        },
        SETTINGS.jwt_secret(),
        algorithm="HS256",
    )
    with pytest.raises(InvalidTicketError):
        tickets.verify_ticket(SETTINGS, access)


def test_a_ticket_signed_with_another_secret_is_rejected() -> None:
    token = jwt.encode(
        {
            "sub": "usr_x",
            "iss": tickets.TICKET_ISSUER,
            "aud": tickets.TICKET_AUDIENCE,
            "iat": utcnow(),
            "exp": utcnow() + timedelta(minutes=1),
            "typ": "ws",
            "org": str(uuid4()),
            "arc": [],
        },
        "a-different-secret-that-is-long-enough-for-hs256",
        algorithm="HS256",
    )
    with pytest.raises(InvalidTicketError):
        tickets.verify_ticket(SETTINGS, token)

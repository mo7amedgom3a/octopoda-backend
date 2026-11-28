"""Unit tests for the auth primitives: API tokens, argon2 hashing and HS256 access tokens."""

import pytest

from app.core.security import (
    InvalidTokenError,
    create_access_token,
    decode_access_token,
    hash_token_secret,
    new_api_token,
    parse_api_token,
    verify_token_secret,
)

ISSUER = "octopoda"
AUDIENCE = "octopoda-api"
SECRET = "unit-test-secret-0123456789abcdef"  # noqa: S105 - test fixture


def test_api_token_round_trip() -> None:
    parts = new_api_token()
    assert parts.prefix.startswith("oct_")
    assert len(parts.prefix) == 12  # 'oct_' + 8 Crockford chars
    assert len(parts.secret) == 64  # 32 bytes hex
    assert parts.token == f"{parts.prefix}_{parts.secret}"
    assert parse_api_token(parts.token) == (parts.prefix, parts.secret)


def test_api_token_prefix_fits_the_column() -> None:
    assert len(new_api_token().prefix) <= 32


def test_parse_rejects_malformed_tokens() -> None:
    for raw in (
        "",
        "abc",
        "oct_",
        "oct_12345678",  # no secret
        "oct_12345678_",  # empty secret
        "oct_123_abc",  # short prefix
        "oct_IIIIIIII_secret",  # I is not in the Crockford alphabet
        "jwt_like.payload.signature",
    ):
        assert parse_api_token(raw) is None, raw


def test_parse_accepts_underscores_inside_the_secret() -> None:
    assert parse_api_token("oct_ABCDEFGH_a_b_c") == ("oct_ABCDEFGH", "a_b_c")


def test_secret_hashing_round_trip() -> None:
    digest = hash_token_secret("super-secret-value")
    assert digest.startswith("$argon2id$")
    assert "super-secret-value" not in digest
    assert verify_token_secret(digest, "super-secret-value") is True
    assert verify_token_secret(digest, "wrong-secret-value") is False
    assert verify_token_secret("not-a-hash", "super-secret-value") is False


def test_access_token_round_trip() -> None:
    token, expires_at = create_access_token(
        "usr_01ABC",
        issuer=ISSUER,
        audience=AUDIENCE,
        secret=SECRET,
        ttl_minutes=30,
        email="dev@octopoda.local",
    )
    claims = decode_access_token(token, issuer=ISSUER, audience=AUDIENCE, secret=SECRET)
    assert claims["sub"] == "usr_01ABC"
    assert claims["iss"] == ISSUER
    assert claims["aud"] == AUDIENCE
    assert claims["email"] == "dev@octopoda.local"
    assert claims["exp"] > claims["iat"]
    assert int(expires_at.timestamp()) == claims["exp"]


@pytest.mark.parametrize(
    ("token_kwargs", "decode_kwargs"),
    [
        ({"ttl_minutes": -1}, {}),  # already expired
        ({}, {"audience": "another-api"}),
        ({}, {"issuer": "another-issuer"}),
        ({}, {"secret": "a-different-secret-long-enough-for-hs256"}),
    ],
)
def test_invalid_access_tokens_are_rejected(token_kwargs, decode_kwargs) -> None:
    token, _ = create_access_token(
        "usr_01ABC",
        issuer=ISSUER,
        audience=AUDIENCE,
        secret=SECRET,
        ttl_minutes=token_kwargs.get("ttl_minutes", 30),
    )
    with pytest.raises(InvalidTokenError):
        decode_access_token(
            token,
            issuer=decode_kwargs.get("issuer", ISSUER),
            audience=decode_kwargs.get("audience", AUDIENCE),
            secret=decode_kwargs.get("secret", SECRET),
        )


def test_tampered_token_is_rejected() -> None:
    token, _ = create_access_token(
        "usr_01ABC", issuer=ISSUER, audience=AUDIENCE, secret=SECRET, ttl_minutes=30
    )
    tampered = token[:-3] + ("abc" if token[-3:] != "abc" else "xyz")
    with pytest.raises(InvalidTokenError):
        decode_access_token(tampered, issuer=ISSUER, audience=AUDIENCE, secret=SECRET)

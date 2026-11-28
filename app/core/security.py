"""Authentication primitives: API tokens (argon2id) and HS256 access tokens (PyJWT).

Nothing here touches the database or the request; the identity service composes these. Both
formats are deliberately boring and auditable:

- **API token**: ``oct_<8 Crockford chars>_<64 hex chars>``. The prefix is a public lookup key
  (``identity.api_tokens.token_prefix``); the secret is only ever stored as an argon2id hash and
  shown once. Parsing is unambiguous: ``split("_", 2)``.
- **Access token**: short-lived HS256 JWT with ``sub`` (user public id), ``iss``, ``aud``,
  ``iat``, ``exp`` and ``jti``. The organization is *never* a claim — it comes from the request
  path and is checked against membership.
"""

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.shared.clock import utcnow

TOKEN_MARKER = "oct"  # noqa: S105 - token prefix, not a secret
TOKEN_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # noqa: S105 - Crockford base32 alphabet
PREFIX_LENGTH = 8
SECRET_BYTES = 32
ALGORITHM = "HS256"
TOKEN_PARTS = 3

#: argon2id with OWASP-minimum parameters (≈20 ms on a laptop). No verification cache in the MVP,
#: so revocation stays immediate (identity build plan I7).
_hasher = PasswordHasher(
    time_cost=2,
    memory_cost=19456,
    parallelism=1,
    hash_len=32,
    salt_len=16,
)


class TokenError(Exception):
    """A credential could not be parsed or verified."""


class InvalidTokenError(TokenError):
    """Signature, issuer, audience or expiry is wrong."""


@dataclass(frozen=True, slots=True)
class ApiTokenParts:
    prefix: str  # public lookup key, 'oct_AB12CD34'
    secret: str  # shown once, never stored
    token: str  # prefix + '_' + secret, the value the client keeps


def new_api_token() -> ApiTokenParts:
    body = "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(PREFIX_LENGTH))
    prefix = f"{TOKEN_MARKER}_{body}"
    secret = secrets.token_hex(SECRET_BYTES)
    return ApiTokenParts(prefix=prefix, secret=secret, token=f"{prefix}_{secret}")


def parse_api_token(raw: str) -> tuple[str, str] | None:
    """Split a bearer value into ``(prefix, secret)``; ``None`` when it is not an API token."""
    if not raw.startswith(f"{TOKEN_MARKER}_"):
        return None
    parts = raw.split("_", 2)
    if len(parts) != TOKEN_PARTS:
        return None
    marker, body, secret = parts
    if marker != TOKEN_MARKER or len(body) != PREFIX_LENGTH or not secret:
        return None
    if any(char not in TOKEN_ALPHABET for char in body):
        return None
    return f"{marker}_{body}", secret


def hash_token_secret(secret: str) -> str:
    return _hasher.hash(secret)


def verify_token_secret(secret_hash: str, secret: str) -> bool:
    try:
        return _hasher.verify(secret_hash, secret)
    except (VerificationError, InvalidHashError):
        return False


def create_access_token(
    subject: str,
    *,
    issuer: str,
    audience: str,
    secret: str,
    ttl_minutes: int,
    email: str | None = None,
) -> tuple[str, datetime]:
    issued_at = utcnow()
    expires_at = issued_at + timedelta(minutes=ttl_minutes)
    claims: dict[str, Any] = {
        "sub": subject,
        "iss": issuer,
        "aud": audience,
        "iat": issued_at,
        "exp": expires_at,
        "jti": secrets.token_hex(8),
    }
    if email:
        claims["email"] = email
    return jwt.encode(claims, secret, algorithm=ALGORITHM), expires_at


def decode_access_token(token: str, *, issuer: str, audience: str, secret: str) -> dict[str, Any]:
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            secret,
            algorithms=[ALGORITHM],
            audience=audience,
            issuer=issuer,
            options={"require": ["exp", "iat", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise InvalidTokenError(str(exc)) from exc
    return claims

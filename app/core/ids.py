"""Prefixed public identifiers.

The database stores UUIDv7 (``app.shared.ids.new_id``). At the API edge an ID is shown as
``<prefix>_<26 chars Crockford base32>`` (same shape and sort order as a ULID), e.g.
``cmp_01JB7Q...``. ``encode``/``decode`` convert between the two without any lookup.
"""

from enum import StrEnum
from uuid import UUID

from app.shared.ids import new_id as _new_uuid

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_DECODE = {ch: i for i, ch in enumerate(_ALPHABET)}
_LENGTH = 26


class IdPrefix(StrEnum):
    ORGANIZATION = "org"
    USER = "usr"
    MEMBERSHIP = "mem"
    INVITATION = "inv"
    TOKEN = "tok"  # noqa: S105 - id prefix, not a secret
    PROJECT = "prj"
    ARCHITECTURE = "arc"
    COMPONENT = "cmp"
    EDGE = "edg"
    CHANGE_SET = "cs"
    PROPOSAL = "prp"
    CONFLICT = "cfl"
    VERSION = "ver"
    EVIDENCE = "evd"
    FINDING = "fnd"
    RUN = "run"
    JOB = "job"
    IMPORT = "imp"
    EXPORT = "exp"
    SESSION = "ses"
    MESSAGE = "msg"
    EVENT = "evt"
    REQUEST = "req"
    WORKSPACE = "ws"
    AUDIT_EVENT = "aud"
    SYNC_ATTEMPT = "syn"
    GIT_INSTALLATION = "git"
    PULL_REQUEST = "pr"
    AGENT_RUN = "agr"
    TOOL_CALL = "tcl"
    TERRAFORM_PLAN = "tfp"
    ONBOARDING = "onb"


def encode(prefix: IdPrefix, value: UUID) -> str:
    n = value.int
    chars = []
    for _ in range(_LENGTH):
        chars.append(_ALPHABET[n & 0x1F])
        n >>= 5
    return f"{prefix.value}_{''.join(reversed(chars))}"


def decode(public_id: str, expected: IdPrefix | None = None) -> UUID:
    prefix, sep, body = public_id.partition("_")
    if not sep or len(body) != _LENGTH:
        raise ValueError(f"Malformed id: {public_id!r}")
    if expected is not None and prefix != expected.value:
        raise ValueError(f"Expected a {expected.value}_ id, got {public_id!r}")
    n = 0
    for ch in body.upper():
        if ch not in _DECODE:
            raise ValueError(f"Malformed id: {public_id!r}")
        n = (n << 5) | _DECODE[ch]
    if n >> 128:
        raise ValueError(f"Malformed id: {public_id!r}")
    return UUID(int=n)


def new_id(prefix: IdPrefix) -> str:
    """Generate a new public id (for values that are only ever public, e.g. request ids)."""
    return encode(prefix, _new_uuid())

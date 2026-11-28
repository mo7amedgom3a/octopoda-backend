"""Data transfer objects returned by identity use cases."""

from dataclasses import dataclass
from datetime import datetime

from app.modules.identity.domain.entities import ApiToken, Organization
from app.shared.authz import Role
from app.shared.vocabulary import ActorRef


@dataclass(frozen=True, slots=True)
class DevToken:
    """A dev sign-in: the JWT plus everything the client needs to start calling the API."""

    access_token: str
    expires_at: datetime
    actor: ActorRef
    organization: Organization
    role: Role
    scopes: frozenset[str]


@dataclass(frozen=True, slots=True)
class IssuedToken:
    """The only moment the plaintext secret exists; ``token`` holds the hash + metadata."""

    token: ApiToken
    secret: str


@dataclass(frozen=True, slots=True)
class MembershipView:
    organization: Organization
    role: Role

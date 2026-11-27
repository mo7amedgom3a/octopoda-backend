"""Cross-module vocabulary: values shared by several bounded contexts.

Kept deliberately small. A value belongs here only when two or more modules persist it with the
same meaning (e.g. the authority of a field, the type of an actor, a severity).
"""

from enum import StrEnum
from uuid import UUID

from app.shared.entity import Document


class Authority(StrEnum):
    """Who owns a persisted path (08 §3.7)."""

    USER = "user"
    TERRAFORM = "terraform"
    CLOUD = "cloud"
    DERIVED = "derived"
    EVIDENCE = "evidence"


class ActorType(StrEnum):
    USER = "user"
    AGENT = "agent"
    CI = "ci"
    SYSTEM = "system"


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class SubjectType(StrEnum):
    """Kinds of graph subjects that evidence, provenance and conflicts can point at."""

    COMPONENT = "component"
    CONNECTION = "connection"
    ARCHITECTURE = "architecture"
    VERSION = "version"


class Provider(StrEnum):
    AWS = "aws"
    GCP = "gcp"
    AZURE = "azure"


class ActorRef(Document):
    """Who did something: a user, an agent (with its client), CI or the system."""

    type: ActorType
    id: str
    name: str | None = None
    client: str | None = None  # e.g. 'claude-code', 'cursor', 'github-actions'
    token_id: UUID | None = None


class Money(Document):
    amount_cents: int
    currency: str = "USD"


class Intent(StrEnum):
    """Connection intent (internal vocabulary, decision D2). The public API's 7 coarse intents map
    onto these: invoke→invokes, read→reads_from, write→writes_to, read-write→reads_writes,
    publish→publishes_to, subscribe→subscribes_to, connect→routes_to/egress_to."""

    ROUTES_TO = "routes_to"
    INVOKES = "invokes"
    READS_FROM = "reads_from"
    WRITES_TO = "writes_to"
    READS_WRITES = "reads_writes"
    TRIGGERS = "triggers"
    PUBLISHES_TO = "publishes_to"
    SUBSCRIBES_TO = "subscribes_to"
    USES_IDENTITY = "uses_identity"
    SECURED_BY = "secured_by"
    EGRESS_TO = "egress_to"

"""Output DTOs (no ORM leakage)."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class TerminalTicketView:
    ticket: str
    workspace_id: str  # public ws_ id
    path: str  # gateway path, relative to the API origin
    url: str | None  # absolute wss:// URL when a public gateway URL is configured
    protocol: str
    expires_at: datetime
    ttl_seconds: int


@dataclass(frozen=True, slots=True)
class StatusUpdate:
    """One status write requested by the lifecycle workflow (JSON-safe input)."""

    workspace_id: str  # UUID string
    status: str
    node_id: str | None = None
    container_id: str | None = None
    runtime: str | None = None
    error: dict[str, str] | None = None


@dataclass(frozen=True, slots=True)
class FilesWritten:
    """What Load Terraform copied into a sandbox."""

    path: str  # absolute path inside the sandbox (/workspace/<folder>)
    files: int
    bytes: int
    label: str  # what was rendered ("version 12", "the live head", "proposal prp_…")

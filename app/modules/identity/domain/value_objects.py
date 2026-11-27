"""Identity value objects: roles, plans, token kinds and scopes."""

from enum import StrEnum

from app.shared.entity import Document


class Plan(StrEnum):
    FREE = "free"
    DESIGN_PARTNER = "design_partner"
    PRO = "pro"
    TEAM = "team"
    ENTERPRISE = "enterprise"


class Role(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    ENGINEER = "engineer"
    VIEWER = "viewer"


class TokenKind(StrEnum):
    CI = "ci"
    MCP = "mcp"
    PERSONAL = "personal"


class Scope(StrEnum):
    ARCH_READ = "arch:read"
    ARCH_PROPOSE = "arch:propose"
    ARCH_WRITE = "arch:write"
    EVIDENCE_READ = "evidence:read"
    TEMPLATE_READ = "template:read"
    RUNS_WRITE = "runs:write"
    PROOFS_REQUEST = "proofs:request"
    BILLING_READ = "billing:read"
    ADMIN = "admin"


class OrgSettings(Document):
    """Org-level preferences. Open document: new keys are additive."""

    default_region: str | None = None
    require_approval_for_destructive: bool = True


class ToolPermissions(Document):
    """Per-tool MCP switches on a token (AG-3). Missing tool = enabled by scope."""

    disabled_tools: list[str] = []


class Limits(Document):
    """Plan entitlements (BI-1). ``None`` = unlimited."""

    seats: int | None = None
    projects: int | None = None
    architectures: int | None = None
    imports_per_month: int | None = None
    scans_per_month: int | None = None
    agent_calls_per_month: int | None = None

"""Identity value objects: roles, plans, token kinds and scopes.

``Role`` and ``Scope`` are defined in the shared kernel (``app/shared/authz.py``) and re-exported
here: several modules check them, and modules may not import each other. Existing imports of
``app.modules.identity.domain.value_objects.Role`` keep working.
"""

from enum import StrEnum

from app.shared.authz import Role, Scope
from app.shared.entity import Document

__all__ = ["Limits", "OrgSettings", "Plan", "Role", "Scope", "TokenKind", "ToolPermissions"]


class Plan(StrEnum):
    FREE = "free"
    DESIGN_PARTNER = "design_partner"
    PRO = "pro"
    TEAM = "team"
    ENTERPRISE = "enterprise"


class TokenKind(StrEnum):
    CI = "ci"
    MCP = "mcp"
    PERSONAL = "personal"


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

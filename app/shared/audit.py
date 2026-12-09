"""Cross-module audit vocabulary: the closed action taxonomy and the append contract.

Every module that performs a trust-relevant action (apply a change set, accept a proposal, issue a
token, start an export…) appends an audit record. Modules may not import each other, so the record
shape and the ``AuditTrail`` protocol live in the shared kernel; the ``audit`` module implements
it (``AuditService``) and the composition root injects it. Pure data — no I/O.

Rules: ``action`` and ``outcome`` come from the closed sets below (add, never rename); ``detail`` is
small and safe (ids, counts, reasons). The audit module redacts it again anyway.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID

from app.shared.vocabulary import ActorRef


class AuditAction(StrEnum):
    """Closed taxonomy (``<subject>.<verb>``). Add values; never rename them."""

    CHANGE_SET_APPLIED = "change_set.applied"
    CHANGE_SET_REJECTED = "change_set.rejected"
    CHANGE_SET_CONFLICTED = "change_set.conflicted"
    CONFLICT_RESOLVED = "conflict.resolved"
    PROPOSAL_CREATED = "proposal.created"
    PROPOSAL_ACCEPTED = "proposal.accepted"
    PROPOSAL_REJECTED = "proposal.rejected"
    TOKEN_CREATED = "token.created"  # noqa: S105 - an action name, not a secret
    TOKEN_REVOKED = "token.revoked"  # noqa: S105 - an action name, not a secret
    IMPORT_STARTED = "import.started"
    IMPORT_FINISHED = "import.finished"
    EXPORT_STARTED = "export.started"
    TERRAFORM_PLAN_DRAFTED = "terraform_plan.drafted"
    TERRAFORM_PLAN_APPROVED = "terraform_plan.approved"
    SCAN_STARTED = "scan.started"
    SCAN_POLICY_UPDATED = "scan.policy_updated"
    FINDING_WAIVED = "finding.waived"
    FINDING_WAIVER_REVOKED = "finding.waiver_revoked"
    FINDING_FIX_PROPOSED = "finding.fix_proposed"
    MCP_TOOL_CALL = "mcp.tool_call"
    AGENT_RUN = "agent.run"
    AGENT_TOOL_CALL = "agent.tool_call"
    GIT_WEBHOOK = "git.webhook"
    GIT_INSTALLATION_CHANGED = "git.installation_changed"
    GIT_REPOSITORY_CONNECTED = "git.repository_connected"
    GIT_REPOSITORY_DISCONNECTED = "git.repository_disconnected"
    GIT_SYNC_STARTED = "git.sync_started"
    GIT_SYNC_FINISHED = "git.sync_finished"
    GIT_PULL_REQUEST_OPENED = "git.pull_request_opened"
    GIT_EXPORTED = "git.exported"
    GIT_AUTO_APPLIED = "git.auto_applied"
    GIT_ONBOARDING_STARTED = "git.onboarding_started"
    GIT_SYNC_SETTINGS_CHANGED = "git.sync_settings_changed"
    WORKSPACE_FILES_WRITTEN = "workspace.files_written"


class AuditOutcome(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    DENIED = "denied"


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """One trust-relevant fact. ``subject_id`` is a public id (``cs_…``) or a stable string."""

    org_id: UUID
    actor: ActorRef
    action: AuditAction
    subject_type: str
    subject_id: str
    outcome: AuditOutcome = AuditOutcome.SUCCESS
    project_id: UUID | None = None
    architecture_id: UUID | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    #: Optional dedupe key: a second append with the same (org, action, key) is a no-op.
    idempotency_key: str | None = None


class AuditTrail(Protocol):
    """Append-only sink. Implementations write in the caller's transaction (fail closed)."""

    async def record(self, entry: AuditEntry) -> None: ...


class NullAuditTrail:
    """Default for code paths and tests that are not wired to the audit module."""

    async def record(self, entry: AuditEntry) -> None:
        return None


__all__ = ["AuditAction", "AuditEntry", "AuditOutcome", "AuditTrail", "NullAuditTrail"]

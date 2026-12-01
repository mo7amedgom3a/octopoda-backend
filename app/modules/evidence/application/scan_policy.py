"""Per-project scan policy: opt into auto-scan on version creation (admin+)."""

from __future__ import annotations

from uuid import UUID

from app.core.ids import IdPrefix, encode
from app.modules.evidence.application.policy import ensure_project_visible, require_policy, require_read
from app.modules.evidence.domain.entities import ScanPolicy
from app.modules.evidence.domain.repositories import ScanPolicyRepository
from app.shared.audit import AuditAction, AuditEntry, AuditTrail, NullAuditTrail
from app.shared.authz import ActorContext
from app.shared.clock import utcnow


class ScanPolicyService:
    def __init__(self, policies: ScanPolicyRepository, *, audit: AuditTrail | None = None) -> None:
        self._policies = policies
        self._audit = audit or NullAuditTrail()

    async def get(self, actor: ActorContext, project_id: UUID) -> ScanPolicy:
        """The stored policy, or the default (auto-scan off) when none was ever saved."""
        require_read(actor)
        ensure_project_visible(actor, project_id)
        stored = await self._policies.get(actor.org_id, project_id)
        return stored or ScanPolicy(org_id=actor.org_id, project_id=project_id)

    async def update(self, actor: ActorContext, project_id: UUID, *, auto_scan: bool) -> ScanPolicy:
        require_policy(actor)
        ensure_project_visible(actor, project_id)
        before = await self._policies.get(actor.org_id, project_id)
        now = utcnow()
        policy = await self._policies.upsert(
            ScanPolicy(
                **({"id": before.id} if before is not None else {}),
                org_id=actor.org_id,
                project_id=project_id,
                auto_scan=auto_scan,
                updated_by=actor.actor,
                created_at=before.created_at if before is not None else now,
                updated_at=now,
            )
        )
        if before is None or before.auto_scan != auto_scan:
            await self._audit.record(
                AuditEntry(
                    org_id=actor.org_id,
                    actor=actor.actor,
                    action=AuditAction.SCAN_POLICY_UPDATED,
                    subject_type="project",
                    subject_id=encode(IdPrefix.PROJECT, project_id),
                    project_id=project_id,
                    detail={"autoScan": auto_scan},
                )
            )
        return policy


__all__ = ["ScanPolicyService"]

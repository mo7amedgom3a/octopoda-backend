"""Finding actions: waivers and one-click fixes.

A waiver is a reasoned exception with an optional expiry; it changes the finding's display status,
never the evidence. A fix is only ever a proposal through the warehouse: evidence never writes the
graph and never applies a change.
"""

import hashlib
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import idempotency as keys
from app.core.errors import ConflictError, ForbiddenError, NotFoundError, OctopodaError
from app.core.ids import IdPrefix, decode, encode
from app.modules.evidence.application.policy import (
    ERROR_FIX,
    ERROR_IDEMPOTENCY,
    ERROR_NOT_FOUND,
    ERROR_WAIVER,
    require_fix,
    require_waive,
)
from app.modules.evidence.domain.entities import Finding, FindingWaiver
from app.modules.evidence.domain.repositories import (
    FindingRepository,
    FindingWaiverRepository,
)
from app.modules.evidence.domain.value_objects import FindingStatus
from app.modules.evidence.ports.outbound import FixProposer, ProposalRefDTO
from app.shared.audit import AuditAction, AuditEntry, AuditTrail, NullAuditTrail
from app.shared.authz import ActorContext
from app.shared.clock import utcnow

MAX_REASON = 2000
MAX_TITLE = 200
MAX_OPS = 200
MAX_IDEMPOTENCY_KEY = 255


class WaiverInputError(OctopodaError):
    status_code = 422
    code = ERROR_WAIVER


class FixInputError(OctopodaError):
    status_code = 422
    code = ERROR_FIX


class FixUnavailableError(OctopodaError):
    status_code = 409
    code = ERROR_FIX


def _actor_uuid(actor: ActorContext) -> UUID:
    if actor.token_id is not None:
        return actor.token_id
    try:
        return decode(actor.actor.id, IdPrefix.USER)
    except ValueError as exc:
        raise ForbiddenError("A waiver needs a person or a token actor", code=ERROR_WAIVER) from exc


class FindingService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        findings: FindingRepository,
        waivers: FindingWaiverRepository,
        proposer: FixProposer,
        audit: AuditTrail | None = None,
    ) -> None:
        self._audit = audit or NullAuditTrail()
        self._session = session
        self._findings = findings
        self._waivers = waivers
        self._proposer = proposer

    async def waive(
        self,
        actor: ActorContext,
        finding: Finding,
        *,
        reason: str,
        expires_at: datetime | None,
    ) -> FindingWaiver:
        require_waive(actor)
        reason = reason.strip()
        if not reason or len(reason) > MAX_REASON:
            raise WaiverInputError(f"reason must be 1..{MAX_REASON} characters")
        now = utcnow()
        if expires_at is not None and expires_at <= now:
            raise WaiverInputError("expiresAt must be in the future")
        previous = await self._waivers.active(actor.org_id, finding.fingerprint, at=now)
        if previous is not None:
            await self._waivers.revoke(previous.id, at=now)
        waiver = FindingWaiver(
            org_id=actor.org_id,
            fingerprint=finding.fingerprint,
            reason=reason,
            waived_by=_actor_uuid(actor),
            expires_at=expires_at,
        )
        await self._waivers.insert(waiver)
        finding.status = FindingStatus.WAIVED
        await self._findings.update(finding)
        await self._record(
            actor,
            AuditAction.FINDING_WAIVED,
            finding,
            {"reason": reason, "expiresAt": expires_at.isoformat() if expires_at else None},
        )
        return waiver

    async def revoke_waiver(self, actor: ActorContext, finding: Finding) -> Finding:
        require_waive(actor)
        now = utcnow()
        waiver = await self._waivers.active(actor.org_id, finding.fingerprint, at=now)
        if waiver is not None:
            await self._waivers.revoke(waiver.id, at=now)
        if finding.status == FindingStatus.WAIVED:
            finding.status = FindingStatus.OPEN
            await self._findings.update(finding)
        if waiver is not None:
            await self._record(actor, AuditAction.FINDING_WAIVER_REVOKED, finding, {})
        return finding

    async def fix(
        self,
        actor: ActorContext,
        finding: Finding,
        *,
        title: str | None,
        ops: list[dict[str, Any]],
        idempotency_key: str,
    ) -> ProposalRefDTO:
        require_fix(actor)
        title = (title or f"Fix {finding.rule_id}").strip()
        if not title or len(title) > MAX_TITLE:
            raise FixInputError(f"title must be 1..{MAX_TITLE} characters")
        if not ops or len(ops) > MAX_OPS:
            raise FixInputError(f"ops must contain 1..{MAX_OPS} change operations")
        if not idempotency_key or len(idempotency_key) > MAX_IDEMPOTENCY_KEY:
            raise FixInputError("An Idempotency-Key header (1..255 chars) is required")

        scope = f"POST /v1/findings/{evidence_key(finding)}/fix"
        request_hash = hashlib.sha256(f"{title}:{ops}".encode()).hexdigest()
        stored = await keys.get_response(self._session, org_id=actor.org_id, scope=scope, key=idempotency_key)
        if stored is not None:
            if stored.request_hash != request_hash:
                raise ConflictError(
                    "This Idempotency-Key was used for a different fix", code=ERROR_IDEMPOTENCY
                )
            response = stored.response or {}
            proposal_id = response.get("proposalId")
            change_set_id = response.get("changeSetId")
            if isinstance(proposal_id, str) and isinstance(change_set_id, str):
                return ProposalRefDTO(
                    proposal_id=decode(proposal_id, IdPrefix.PROPOSAL),
                    change_set_id=decode(change_set_id, IdPrefix.CHANGE_SET),
                )
            raise FixUnavailableError("The previous fix no longer exists")

        rational = f"Evidence {finding.rule_id} on {finding.component_id or 'architecture'}"
        reference = await self._proposer.propose_fix(
            actor,
            actor.org_id,
            finding.architecture_id,
            title=title,
            rationale=rational,
            ops=ops,
        )
        if reference is None:
            raise NotFoundError("Architecture not found", code=ERROR_NOT_FOUND)
        await keys.store_response(
            self._session,
            org_id=actor.org_id,
            scope=scope,
            key=idempotency_key,
            request_hash=request_hash,
            response={
                "proposalId": encode(IdPrefix.PROPOSAL, reference.proposal_id),
                "changeSetId": encode(IdPrefix.CHANGE_SET, reference.change_set_id),
            },
        )
        await self._record(
            actor,
            AuditAction.FINDING_FIX_PROPOSED,
            finding,
            {
                "proposalId": encode(IdPrefix.PROPOSAL, reference.proposal_id),
                "changeSetId": encode(IdPrefix.CHANGE_SET, reference.change_set_id),
                "ops": len(ops),
            },
        )
        return reference

    async def _record(
        self, actor: ActorContext, action: AuditAction, finding: Finding, detail: dict[str, Any]
    ) -> None:
        await self._audit.record(
            AuditEntry(
                org_id=actor.org_id,
                actor=actor.actor,
                action=action,
                subject_type="finding",
                subject_id=finding.fingerprint[:64],
                architecture_id=finding.architecture_id,
                detail={"ruleId": finding.rule_id, "tool": finding.tool.value, **detail},
            )
        )


def evidence_key(finding: Finding) -> str:
    """Stable per-finding key for the fix idempotency scope (no extra public id needed)."""
    return finding.fingerprint


__all__ = ["FindingService", "FixInputError", "FixUnavailableError", "WaiverInputError"]

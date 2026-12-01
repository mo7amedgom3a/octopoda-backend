"""Waiver lifecycle: reason/expiry validation, status changes and revocation."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from app.core.errors import ForbiddenError
from app.modules.evidence.application.findings import FindingService, WaiverInputError
from app.modules.evidence.domain.entities import Finding, FindingWaiver
from app.modules.evidence.domain.value_objects import FindingStatus, Tool
from app.shared.authz import ActorContext, Role, scopes_for_role
from app.shared.vocabulary import ActorRef, ActorType, Severity


class FakeFindings:
    def __init__(self, finding: Finding) -> None:
        self.finding = finding
        self.updated = 0

    async def get(self, finding_id: UUID) -> Finding | None:
        return self.finding if finding_id == self.finding.id else None

    async def update(self, finding: Finding) -> None:
        self.updated += 1

    async def refresh_waivers(self, org_id: UUID, at: datetime) -> None:
        return None

    async def upsert(self, finding: Finding) -> Finding:
        return finding

    async def existing_evidence_id(self, org_id, version_id, fingerprint):
        return None

    async def find(self, *args, **kwargs):
        return []

    async def summary(self, *args, **kwargs):
        return {}

    async def mark_absent_fixed(self, *args, **kwargs):
        return 0


class FakeWaivers:
    def __init__(self) -> None:
        self.active_waiver: FindingWaiver | None = None
        self.rows: list[FindingWaiver] = []
        self.revoked: list[UUID] = []

    async def insert(self, waiver: FindingWaiver) -> FindingWaiver:
        self.rows.append(waiver)
        self.active_waiver = waiver
        return waiver

    async def active(self, org_id, fingerprint, *, at):
        return self.active_waiver

    async def active_for_fingerprints(self, org_id, fingerprints, *, at):
        return {}

    async def revoke(self, waiver_id: UUID, *, at: datetime) -> None:
        self.revoked.append(waiver_id)
        self.active_waiver = None


class FakeProposer:
    async def propose_fix(self, *args, **kwargs):
        raise AssertionError("not used by waiver tests")


def actor(role: Role = Role.ENGINEER) -> ActorContext:
    return ActorContext(
        actor=ActorRef(type=ActorType.USER, id="usr_01M8KR8G5SE62RMRX0X5ZCNAD1"),
        org_id=uuid4(),
        org_slug="acme",
        role=role,
        scopes=scopes_for_role(role),
    )


def finding(org_id: UUID) -> Finding:
    now = datetime(2026, 11, 30, tzinfo=UTC)
    return Finding(
        org_id=org_id,
        evidence_id=uuid4(),
        architecture_id=uuid4(),
        version_id=uuid4(),
        run_id=uuid4(),
        rule_id="CKV_AWS_145",
        tool=Tool.CHECKOV,
        severity=Severity.HIGH,
        title="Encrypt the bucket",
        message="missing encryption",
        fingerprint="fingerprint-1",
        status=FindingStatus.OPEN,
        first_seen_at=now,
        last_seen_at=now,
    )


def service(org_id: UUID) -> tuple[FindingService, FakeFindings, FakeWaivers, Finding]:
    found = finding(org_id)
    findings, waivers = FakeFindings(found), FakeWaivers()
    return (
        FindingService(None, findings=findings, waivers=waivers, proposer=FakeProposer()),  # type: ignore[arg-type]
        findings,
        waivers,
        found,
    )


async def test_waive_sets_status_and_revoke_returns_it_to_open() -> None:
    actor_ctx = actor()
    svc, findings, waivers, found = service(actor_ctx.org_id)

    waiver = await svc.waive(actor_ctx, found, reason="accepted risk", expires_at=None)
    assert found.status is FindingStatus.WAIVED
    assert findings.updated == 1
    assert waivers.rows and waivers.rows[0].reason == "accepted risk"
    assert waiver.waived_by is not None

    reopened = await svc.revoke_waiver(actor_ctx, found)
    assert reopened.status is FindingStatus.OPEN
    assert waivers.revoked == [waiver.id]


async def test_waive_requires_a_reason_and_a_future_expiry() -> None:
    actor_ctx = actor()
    svc, _, _, found = service(actor_ctx.org_id)

    with pytest.raises(WaiverInputError):
        await svc.waive(actor_ctx, found, reason=" ", expires_at=None)
    with pytest.raises(WaiverInputError):
        await svc.waive(
            actor_ctx,
            found,
            reason="later",
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
        )


async def test_viewer_cannot_waive() -> None:
    viewer = actor(Role.VIEWER)
    svc, _, _, found = service(viewer.org_id)
    with pytest.raises(ForbiddenError):
        await svc.waive(viewer, found, reason="should fail", expires_at=None)

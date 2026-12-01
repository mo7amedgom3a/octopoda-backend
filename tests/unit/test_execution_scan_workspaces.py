"""Scan-workspace creation: image/profile, replay, per-org cap and the disabled switch."""

from uuid import UUID, uuid4

import pytest

from app.core.config import Settings
from app.modules.execution.application.sandbox import (
    SandboxCapacityError,
    SandboxUnavailableError,
    ScanWorkspaceService,
)
from app.modules.execution.domain.entities import Workspace
from app.modules.execution.domain.value_objects import ImageKey, Profile
from app.shared.vocabulary import ActorRef, ActorType


class FakeWorkspaces:
    def __init__(self) -> None:
        self.rows: dict[tuple[UUID, str], Workspace] = {}
        self.active = 0

    async def insert(self, workspace: Workspace) -> Workspace | None:
        key = (workspace.org_id, workspace.idempotency_key)
        if key in self.rows:
            return None
        self.rows[key] = workspace
        return workspace

    async def get_by_key(self, org_id: UUID, idempotency_key: str) -> Workspace | None:
        return self.rows.get((org_id, idempotency_key))

    async def count_active(self, org_id: UUID, *, images=None) -> int:
        assert images is None or ImageKey.SCANNER in images
        return self.active


def actor() -> ActorRef:
    return ActorRef(type=ActorType.USER, id="usr_1", name="Mohamed")


def service(*, enabled: bool = True, limit: int = 1) -> tuple[ScanWorkspaceService, FakeWorkspaces]:
    repo = FakeWorkspaces()
    settings = Settings(
        environment="test",
        execution_enabled=enabled,
        execution_max_active_scans_per_org=limit,
    )
    return ScanWorkspaceService(repo, settings=settings), repo


async def test_create_uses_the_scanner_image_and_replays() -> None:
    svc, _ = service()
    org, project = uuid4(), uuid4()
    first = await svc.create(
        org_id=org,
        project_id=project,
        actor=actor(),
        idempotency_key="scan-1",
        ttl_seconds=900,
    )
    second = await svc.create(
        org_id=org,
        project_id=project,
        actor=actor(),
        idempotency_key="scan-1",
        ttl_seconds=900,
    )

    assert first.id == second.id
    assert first.image_key is ImageKey.SCANNER
    assert first.profile is Profile.SMALL
    assert first.created_by.id == "usr_1"


async def test_scan_workspaces_have_their_own_cap() -> None:
    svc, repo = service(limit=1)
    repo.active = 1
    with pytest.raises(SandboxCapacityError):
        await svc.create(
            org_id=uuid4(),
            project_id=uuid4(),
            actor=actor(),
            idempotency_key="scan-2",
            ttl_seconds=900,
        )


async def test_disabled_execution_refuses_a_scan() -> None:
    svc, _ = service(enabled=False)
    with pytest.raises(SandboxUnavailableError):
        await svc.create(
            org_id=uuid4(),
            project_id=uuid4(),
            actor=actor(),
            idempotency_key="scan-3",
            ttl_seconds=900,
        )

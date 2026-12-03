"""Architecture sandboxes (the Terminal page): find the caller's sandbox, Load Terraform into it."""

from typing import Any
from uuid import UUID, uuid4

import pytest

from app.core.config import Settings
from app.core.errors import ConflictError, ForbiddenError, NotFoundError
from app.modules.execution.application.services import (
    MAX_TERRAFORM_BYTES,
    InvalidRequestError,
    UnavailableError,
    WorkspaceService,
    folder_name,
)
from app.modules.execution.domain.value_objects import ImageKey, Profile, WorkspaceStatus
from app.modules.execution.infrastructure.orchestrator import Ed25519TicketSigner
from app.modules.execution.ports.outbound import RenderedTerraform
from app.shared.audit import AuditAction, AuditEntry
from app.shared.authz import ActorContext, Role, scopes_for_role
from app.shared.vocabulary import ActorRef, ActorType
from tests.unit.test_execution_workspaces import (
    FakeOrchestrator,
    MemoryTickets,
    MemoryWorkspaces,
    _make_ready,
)

ARC = UUID(int=42)
PROJECT = UUID(int=7)


class FakeTerraform:
    def __init__(self, files: dict[str, str] | None = None) -> None:
        self.files = files if files is not None else {"main.tf": 'resource "aws_s3_bucket" "b" {}\n'}
        self.calls: list[dict[str, Any]] = []

    async def render(
        self, org_id: UUID, architecture_id: UUID, *, version_id=None, proposal_id=None
    ) -> RenderedTerraform | None:
        self.calls.append({"version": version_id, "proposal": proposal_id})
        if not self.files:
            return None
        return RenderedTerraform(files=self.files, label="version 3" if version_id else "the live head")


class MemoryAudit:
    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    async def record(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


def _actor(user: str = "usr_01M8KR8G5SE62RMRX0X5ZCNAD1", role: Role = Role.ENGINEER, org: UUID | None = None):
    return ActorContext(
        actor=ActorRef(type=ActorType.USER, id=user),
        org_id=org or UUID(int=1),
        org_slug="acme",
        role=role,
        scopes=scopes_for_role(role),
    )


def _service(terraform: FakeTerraform | None = None):
    cfg = Settings(environment="test", execution_max_active_per_org=10)
    repo, orch, audit = MemoryWorkspaces(), FakeOrchestrator(), MemoryAudit()
    svc = WorkspaceService(
        repo,
        MemoryTickets(),
        orchestrator=orch,
        signer=Ed25519TicketSigner(cfg),
        settings=cfg,
        terraform=terraform if terraform is not None else FakeTerraform(),
        audit=audit,
    )
    return svc, repo, orch, audit


async def _open(svc: WorkspaceService, actor: ActorContext, key: str = "k1", arc: UUID | None = ARC):
    ws, _ = await svc.create(
        actor,
        project_id=PROJECT,
        profile=Profile.SMALL,
        image_key=ImageKey.WORKBENCH,
        ttl_minutes=None,
        idempotency_key=key,
        architecture_id=arc,
    )
    return ws


async def test_find_returns_only_the_callers_live_sandbox_for_the_architecture() -> None:
    svc, repo, _, _ = _service()
    me, colleague = _actor(), _actor(user="usr_01M8KR8G5SE62RMRX0X5ZCNAD2")
    assert await svc.find_for_architecture(me, ARC) is None

    theirs = await _open(svc, colleague, "k-theirs")
    other_arc = await _open(svc, me, "k-other", arc=UUID(int=43))
    assert await svc.find_for_architecture(me, ARC) is None  # a colleague's or another arc's

    mine = await _open(svc, me, "k-mine")
    found = await svc.find_for_architecture(me, ARC)
    assert found is not None and found.id == mine.id and found.architecture_id == ARC
    assert found.image_key == ImageKey.WORKBENCH
    assert theirs.id != mine.id != other_arc.id

    # A deleted or failed sandbox is not "open" any more.
    repo.rows[mine.id].status = WorkspaceStatus.DELETED
    assert await svc.find_for_architecture(me, ARC) is None


async def test_load_terraform_writes_the_module_under_a_named_folder_and_audits() -> None:
    terraform = FakeTerraform({"main.tf": "a", "modules/net/main.tf": "b"})
    svc, repo, orch, audit = _service(terraform)
    actor = _actor()
    ws = await _open(svc, actor)
    _make_ready(repo, ws)

    written = await svc.write_terraform(
        actor, ws.id, architecture_id=ARC, architecture_name="Orders API", version_id=UUID(int=9)
    )
    assert written.path == "/workspace/orders-api"
    assert written.label == "version 3" and written.files == 3
    workflow_id, files = orch.written[0]
    assert workflow_id == ws.workflow_id
    assert set(files) == {
        "orders-api/main.tf",
        "orders-api/modules/net/main.tf",
        "orders-api/README.octopoda",
    }
    assert "Rendered from version 3" in files["orders-api/README.octopoda"]
    assert "no cloud credentials" in files["orders-api/README.octopoda"]
    assert terraform.calls == [{"version": UUID(int=9), "proposal": None}]

    entry = audit.entries[0]
    assert entry.action is AuditAction.WORKSPACE_FILES_WRITTEN
    assert entry.architecture_id == ARC and entry.detail["files"] == 3


async def test_load_terraform_needs_a_ready_sandbox_a_render_and_an_engineer() -> None:
    svc, repo, orch, _ = _service()
    actor = _actor()
    ws = await _open(svc, actor)
    with pytest.raises(ConflictError):  # still pending
        await svc.write_terraform(actor, ws.id, architecture_id=ARC, architecture_name="a")
    _make_ready(repo, ws)

    with pytest.raises(ForbiddenError):
        await svc.write_terraform(_actor(role=Role.VIEWER), ws.id, architecture_id=ARC, architecture_name="a")
    with pytest.raises(NotFoundError):  # another org cannot see it at all
        await svc.write_terraform(_actor(org=uuid4()), ws.id, architecture_id=ARC, architecture_name="a")

    empty, empty_repo, _, _ = _service(FakeTerraform({}))
    other = await _open(empty, actor)
    _make_ready(empty_repo, other)
    with pytest.raises(NotFoundError):
        await empty.write_terraform(actor, other.id, architecture_id=ARC, architecture_name="a")
    assert orch.written == []


async def test_load_terraform_caps_the_module_size_and_needs_rendering() -> None:
    svc, repo, orch, _ = _service(FakeTerraform({"main.tf": "x" * (MAX_TERRAFORM_BYTES + 1)}))
    actor = _actor()
    ws = await _open(svc, actor)
    _make_ready(repo, ws)
    with pytest.raises(InvalidRequestError):
        await svc.write_terraform(actor, ws.id, architecture_id=ARC, architecture_name="a")
    assert orch.written == []

    cfg = Settings(environment="test")
    bare_repo = MemoryWorkspaces()
    bare = WorkspaceService(
        bare_repo,
        MemoryTickets(),
        orchestrator=FakeOrchestrator(),
        signer=Ed25519TicketSigner(cfg),
        settings=cfg,
    )
    ws2 = await _open(bare, actor)
    _make_ready(bare_repo, ws2)
    with pytest.raises(UnavailableError):
        await bare.write_terraform(actor, ws2.id, architecture_id=ARC, architecture_name="a")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Orders API", "orders-api"),
        ("  --  ", "architecture"),
        ("café/../etc", "caf-etc"),
        ("a" * 80, "a" * 48),
    ],
)
def test_folder_names_are_safe(name: str, expected: str) -> None:
    assert folder_name(name, "architecture") == expected

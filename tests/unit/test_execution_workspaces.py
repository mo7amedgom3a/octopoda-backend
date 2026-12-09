"""Sandbox workspaces: state machine, service rules, terminal tickets and status recording."""

from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from app.core.config import Settings
from app.core.errors import ConflictError, ForbiddenError, NotFoundError
from app.core.ids import IdPrefix, decode
from app.modules.execution.application.dto import StatusUpdate
from app.modules.execution.application.services import (
    ImageRejectedError,
    LimitError,
    StatusRecorder,
    UnavailableError,
    WorkspaceService,
)
from app.modules.execution.domain.entities import TerminalTicket, Workspace
from app.modules.execution.domain.exceptions import InvalidTransitionError
from app.modules.execution.domain.value_objects import (
    ACTIVE_STATUSES,
    ImageKey,
    Profile,
    WorkspaceSignal,
    WorkspaceStatus,
)
from app.modules.execution.infrastructure.orchestrator import Ed25519TicketSigner
from app.shared.authz import ActorContext, Role, scopes_for_role
from app.shared.clock import utcnow
from app.shared.vocabulary import ActorRef, ActorType

# --- fakes -------------------------------------------------------------------------------------


class MemoryWorkspaces:
    def __init__(self) -> None:
        self.rows: dict[UUID, Workspace] = {}

    async def insert(self, workspace: Workspace) -> Workspace | None:
        if any(
            w.org_id == workspace.org_id and w.idempotency_key == workspace.idempotency_key
            for w in self.rows.values()
        ):
            return None
        self.rows[workspace.id] = workspace.model_copy()
        return workspace

    async def get(self, workspace_id: UUID) -> Workspace | None:
        w = self.rows.get(workspace_id)
        return w.model_copy() if w else None

    get_for_update = get

    async def get_by_key(self, org_id: UUID, key: str) -> Workspace | None:
        for w in self.rows.values():
            if w.org_id == org_id and w.idempotency_key == key:
                return w.model_copy()
        return None

    async def update(self, workspace: Workspace) -> Workspace:
        self.rows[workspace.id] = workspace.model_copy()
        return workspace

    async def list_for_project(
        self,
        org_id: UUID,
        project_id: UUID,
        *,
        include_deleted: bool,
        limit: int,
        exclude_images=None,
    ) -> list[Workspace]:
        return [
            w
            for w in self.rows.values()
            if w.org_id == org_id
            and w.project_id == project_id
            and (include_deleted or w.status != WorkspaceStatus.DELETED)
        ][:limit]

    async def latest_for_architecture(
        self, org_id: UUID, architecture_id: UUID, *, statuses
    ) -> list[Workspace]:
        found = [
            w
            for w in self.rows.values()
            if w.org_id == org_id and w.architecture_id == architecture_id and w.status in statuses
        ]
        return sorted(found, key=lambda w: w.created_at, reverse=True)

    async def count_active(self, org_id: UUID, *, images=None, exclude_images=None) -> int:
        active = [w for w in self.rows.values() if w.org_id == org_id and w.status in ACTIVE_STATUSES]
        if images is not None:
            active = [w for w in active if w.image_key in images]
        if exclude_images is not None:
            active = [w for w in active if w.image_key not in exclude_images]
        return len(active)


class MemoryTickets:
    def __init__(self) -> None:
        self.rows: list[TerminalTicket] = []

    async def insert(self, ticket: TerminalTicket) -> TerminalTicket:
        self.rows.append(ticket)
        return ticket


class FakeOrchestrator:
    def __init__(self) -> None:
        self.started: list[tuple[UUID, str, int]] = []
        self.signals: list[tuple[str, WorkspaceSignal]] = []
        self.written: list[tuple[str, dict[str, str]]] = []
        self.connected = True

    async def engine_connected(self) -> bool:
        return self.connected

    async def start_lifecycle(
        self, workspace: Workspace, *, workspace_public_id: str, ttl_seconds: int
    ) -> str:
        self.started.append((workspace.id, workspace_public_id, ttl_seconds))
        return workspace.workflow_id or ""

    async def signal(self, workflow_id: str, signal: WorkspaceSignal) -> None:
        self.signals.append((workflow_id, signal))

    async def write_files(self, workflow_id: str, files: dict[str, str]) -> dict[str, Any]:
        self.written.append((workflow_id, files))
        return {"files_written": len(files), "bytes_written": sum(len(c) for c in files.values())}


@pytest.fixture(scope="module")
def keypair(tmp_path_factory: pytest.TempPathFactory) -> tuple[str, Any]:
    key = Ed25519PrivateKey.generate()
    path = tmp_path_factory.mktemp("keys") / "ticket.pem"
    path.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    return str(path), key.public_key()


def _actor(role: Role = Role.ENGINEER, org_id: UUID | None = None) -> ActorContext:
    return ActorContext(
        actor=ActorRef(type=ActorType.USER, id="usr_01M8KR8G5SE62RMRX0X5ZCNAD1"),
        org_id=org_id or uuid4(),
        org_slug="acme",
        role=role,
        scopes=scopes_for_role(role),
    )


def _service(
    key_path: str | None = None, *, orchestrator: FakeOrchestrator | None = None, **settings: Any
) -> tuple[WorkspaceService, MemoryWorkspaces, MemoryTickets, FakeOrchestrator]:
    cfg = Settings(environment="test", execution_ticket_private_key_path=key_path, **settings)
    repo, tickets, orch = MemoryWorkspaces(), MemoryTickets(), orchestrator or FakeOrchestrator()
    svc = WorkspaceService(repo, tickets, orchestrator=orch, signer=Ed25519TicketSigner(cfg), settings=cfg)
    return svc, repo, tickets, orch


async def _create(svc: WorkspaceService, actor: ActorContext, key: str = "k1", **kw: Any) -> Workspace:
    ws, _ = await svc.create(
        actor,
        project_id=kw.pop("project_id", UUID(int=7)),
        profile=kw.pop("profile", Profile.SMALL),
        image_key=kw.pop("image_key", ImageKey.TERRAFORM),
        ttl_minutes=kw.pop("ttl_minutes", None),
        idempotency_key=key,
    )
    return ws


def _make_ready(repo: MemoryWorkspaces, ws: Workspace) -> None:
    stored = repo.rows[ws.id]
    stored.transition_to(WorkspaceStatus.PROVISIONING, at=utcnow())
    stored.transition_to(WorkspaceStatus.READY, at=utcnow())
    stored.node_id, stored.container_id, stored.runtime = "exec-node-1", f"octo-ws_{ws.id.hex[:8]}", "gvisor"


# --- state machine -----------------------------------------------------------------------------


def test_happy_path_transitions() -> None:
    ws = Workspace(
        org_id=uuid4(),
        project_id=uuid4(),
        created_by=ActorRef(type=ActorType.USER, id="u"),
        profile=Profile.SMALL,
        image_key=ImageKey.BASE,
        idempotency_key="k",
        expires_at=utcnow() + timedelta(hours=1),
    )
    now = utcnow()
    for target in (
        "provisioning",
        "ready",
        "stopping",
        "stopped",
        "provisioning",
        "ready",
        "deleting",
        "deleted",
    ):
        assert ws.transition_to(WorkspaceStatus(target), at=now)
    assert ws.ready_at is not None and ws.deleted_at is not None
    assert not ws.transition_to(WorkspaceStatus.DELETED, at=now)  # idempotent re-apply
    with pytest.raises(InvalidTransitionError):
        ws.transition_to(WorkspaceStatus.READY, at=now)  # nothing leaves DELETED


@pytest.mark.parametrize(
    ("start", "target"),
    [("pending", "ready"), ("ready", "stopped"), ("stopped", "ready"), ("deleted", "provisioning")],
)
def test_illegal_transitions(start: str, target: str) -> None:
    ws = Workspace(
        org_id=uuid4(),
        project_id=uuid4(),
        created_by=ActorRef(type=ActorType.USER, id="u"),
        profile=Profile.SMALL,
        image_key=ImageKey.BASE,
        idempotency_key="k",
        expires_at=utcnow(),
        status=WorkspaceStatus(start),
    )
    with pytest.raises(InvalidTransitionError):
        ws.transition_to(WorkspaceStatus(target), at=utcnow())


# --- service -----------------------------------------------------------------------------------


async def test_create_is_idempotent_and_launch_starts_workflow_once() -> None:
    svc, repo, _, orch = _service()
    actor = _actor()
    ws = await _create(svc, actor)
    again, replayed = await svc.create(
        actor,
        project_id=UUID(int=7),
        profile=Profile.SMALL,
        image_key=ImageKey.TERRAFORM,
        ttl_minutes=None,
        idempotency_key="k1",
    )
    assert replayed and again.id == ws.id and len(repo.rows) == 1
    assert ws.workflow_id == f"workspace-{ws.id}"
    await svc.launch(ws)
    assert len(orch.started) == 1
    _, public, ttl = orch.started[0]
    assert decode(public, IdPrefix.WORKSPACE) == ws.id and 3000 < ttl <= 3600


async def test_idempotency_key_reuse_with_different_body_conflicts() -> None:
    svc, *_ = _service()
    actor = _actor()
    await _create(svc, actor)
    with pytest.raises(ConflictError):
        await _create(svc, actor, profile=Profile.MEDIUM)


async def test_org_limit_and_ttl_cap() -> None:
    svc, repo, _, _ = _service(execution_max_active_per_org=1, execution_max_ttl_minutes=120)
    actor = _actor()
    ws = await _create(svc, actor, ttl_minutes=480)
    assert (ws.expires_at - ws.created_at) == timedelta(minutes=120)
    with pytest.raises(LimitError):
        await _create(svc, actor, key="k2")
    repo.rows[ws.id].status = WorkspaceStatus.DELETED  # deleted ones no longer count
    await _create(svc, actor, key="k3")


async def test_viewer_cannot_run_and_other_org_cannot_read() -> None:
    svc, *_ = _service()
    with pytest.raises(ForbiddenError):
        await _create(svc, _actor(Role.VIEWER))
    ws = await _create(svc, _actor())
    with pytest.raises(NotFoundError):
        await svc.load(_actor(), ws.id)  # different org → 404, never 403


async def test_signals_are_state_checked() -> None:
    svc, repo, _, orch = _service()
    actor = _actor()
    ws = await _create(svc, actor)
    with pytest.raises(ConflictError):
        await svc.stop(actor, ws.id)  # still pending
    _make_ready(repo, ws)
    await svc.stop(actor, ws.id)
    await svc.delete(actor, ws.id)
    assert [s for _, s in orch.signals] == [WorkspaceSignal.STOP, WorkspaceSignal.DELETE]
    repo.rows[ws.id].status = WorkspaceStatus.DELETING
    await svc.delete(actor, ws.id)  # idempotent: no second signal
    assert len(orch.signals) == 2


async def test_unavailable_orchestrator_is_503() -> None:
    cfg = Settings(environment="test")
    svc = WorkspaceService(
        MemoryWorkspaces(), MemoryTickets(), orchestrator=None, signer=Ed25519TicketSigner(cfg), settings=cfg
    )
    ws = await _create(svc, _actor())
    with pytest.raises(UnavailableError):
        await svc.launch(ws)


async def test_no_engine_polling_is_503_before_any_row() -> None:
    orchestrator = FakeOrchestrator()
    orchestrator.connected = False  # nothing polls the execution queue (e.g. a laptop stack)
    svc, repo, _, _ = _service(orchestrator=orchestrator)
    with pytest.raises(UnavailableError) as raised:
        await _create(svc, _actor())
    assert raised.value.code == "OCTO_EXEC_503_NO_ENGINE"
    assert repo.rows == {} and orchestrator.started == []


# --- terminal tickets --------------------------------------------------------------------------


async def test_terminal_ticket_claims(keypair: tuple[str, Any]) -> None:
    path, public_key = keypair
    svc, repo, tickets, _ = _service(path, execution_gateway_public_url="wss://exec.example.com")
    actor = _actor()
    ws = await _create(svc, actor)
    with pytest.raises(ConflictError):
        await svc.issue_terminal_ticket(actor, ws.id)  # not ready yet
    _make_ready(repo, ws)

    view = await svc.issue_terminal_ticket(actor, ws.id)
    claims = jwt.decode(
        view.ticket, public_key, algorithms=["EdDSA"], audience="octopoda-exec", issuer="octopoda"
    )
    assert claims["typ"] == "terminal"
    assert claims["ws"] == view.workspace_id and decode(view.workspace_id, IdPrefix.WORKSPACE) == ws.id
    assert claims["cid"] == repo.rows[ws.id].container_id and claims["node"] == "exec-node-1"
    assert claims["sub"] == actor.actor.id and claims["exp"] - claims["iat"] == 30
    assert view.path == f"/exec/v1/workspaces/{view.workspace_id}/terminal"
    assert view.url == f"wss://exec.example.com{view.path}" and view.protocol == "octopoda.terminal.v1"
    assert tickets.rows[0].jti == claims["jti"]

    second = await svc.issue_terminal_ticket(actor, ws.id)
    assert jwt.decode(second.ticket, options={"verify_signature": False})["jti"] != claims["jti"]


async def test_terminal_ticket_requires_key_and_role(keypair: tuple[str, Any]) -> None:
    svc, repo, _, _ = _service(None)
    actor = _actor()
    ws = await _create(svc, actor)
    _make_ready(repo, ws)
    with pytest.raises(UnavailableError):
        await svc.issue_terminal_ticket(actor, ws.id)

    svc2, repo2, _, _ = _service(keypair[0])
    owner = _actor()
    ws2 = await _create(svc2, owner)
    _make_ready(repo2, ws2)
    viewer = _actor(Role.VIEWER, org_id=owner.org_id)
    with pytest.raises(ForbiddenError):
        await svc2.issue_terminal_ticket(viewer, ws2.id)


# --- status recorder ---------------------------------------------------------------------------


async def test_status_recorder_is_idempotent_and_ignores_illegal_updates() -> None:
    svc, repo, _, _ = _service()
    ws = await _create(svc, _actor())
    rec = StatusRecorder(repo)
    wid = str(ws.id)
    assert await rec.apply(StatusUpdate(workspace_id=wid, status="provisioning"))
    assert await rec.apply(
        StatusUpdate(workspace_id=wid, status="ready", node_id="n1", container_id="octo-x", runtime="gvisor")
    )
    assert not await rec.apply(StatusUpdate(workspace_id=wid, status="ready"))  # duplicate delivery
    assert not await rec.apply(StatusUpdate(workspace_id=wid, status="pending"))  # illegal → ignored
    stored = repo.rows[ws.id]
    assert stored.status == WorkspaceStatus.READY and stored.container_id == "octo-x"
    assert not await rec.apply(StatusUpdate(workspace_id=str(uuid4()), status="ready"))


async def test_scanner_image_is_internal_to_evidence() -> None:
    svc, _, _, _ = _service()
    with pytest.raises(ImageRejectedError):
        await _create(svc, _actor(), image_key=ImageKey.SCANNER)

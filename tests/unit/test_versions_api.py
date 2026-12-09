"""Version graph serialization: revision documents reference public component ids."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

from app.core.ids import IdPrefix, encode
from app.modules.versions.api.router import _graph
from app.modules.versions.application.dto import VersionView
from app.modules.versions.domain.value_objects import VersionStatus
from app.modules.versions.ports.outbound import RevisionDoc


def _doc(
    subject: UUID, subject_type: str = "component", document: dict[str, Any] | None = None
) -> RevisionDoc:
    return RevisionDoc(
        revision_id=uuid4(), subject_id=subject, subject_type=subject_type, document=document or {}
    )


def test_resolves_parent_and_edge_endpoints_to_public_ids() -> None:
    vpc, subnet = uuid4(), uuid4()
    components = (
        _doc(vpc, document={"kind": "aws_vpc", "name": "orders-vpc", "parentId": None}),
        _doc(
            subnet,
            document={
                "kind": "aws_subnet",
                "name": "private-a",
                "parentId": str(vpc),
            },
        ),
    )
    connection = _doc(
        uuid4(),
        subject_type="connection",
        document={"fromId": str(subnet), "toId": str(vpc), "intent": "routes_to"},
    )
    version = SimpleNamespace(
        id=uuid4(),
        architecture_id=uuid4(),
        seq=2,
        label="v2",
        parent_version_id=None,
        change_set_id=None,
        graph_revision=2,
        status=VersionStatus.READY,
        message="canvas change set",
        graph_hash="hash",
        source_commit=None,
        created_by=SimpleNamespace(type=SimpleNamespace(value="user"), id="usr_1", name="Ada", client=None),
        created_at=datetime.now(UTC),
    )

    out = _graph(VersionView(version=version, components=components, connections=(connection,)))  # type: ignore[arg-type]

    assert out.components[1].document["parentId"] == encode(IdPrefix.COMPONENT, vpc)
    assert out.connections[0].document["fromId"] == encode(IdPrefix.COMPONENT, subnet)
    assert out.connections[0].document["toId"] == encode(IdPrefix.COMPONENT, vpc)

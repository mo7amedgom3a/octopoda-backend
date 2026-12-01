"""Canvas actions → change-set ops (pure translator)."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import TypeAdapter

from app.modules.ui_schema.application import controllers as c
from app.modules.ui_schema.ports.outbound import GraphEdge, GraphNode, GraphSnapshot, KindView, Placement
from app.modules.warehouse.application.serialization import decode_public_ids
from app.modules.warehouse.domain.change_set.ops import ChangeOp

OPS = TypeAdapter(list[ChangeOp])
VPC, SUBNET, FN, BUCKET, QUEUE, EDGE = (uuid4() for _ in range(6))


def kind(
    type_key: str, parents: tuple[str, ...] = (), connections: dict[str, tuple[str, ...]] | None = None
) -> KindView:
    return KindView(
        type_key=type_key,
        display_name=type_key,
        shape="node",
        icon_url=None,
        is_container=False,
        defaults={},
        json_schema=None,
        ui_hints={},
        allowed_parents=parents,
        connections=connections or {},
    )


KINDS = {
    "aws_vpc": kind("aws_vpc"),
    "aws_subnet": kind("aws_subnet", ("aws_vpc",)),
    "aws_lambda_function": kind(
        "aws_lambda_function",
        ("aws_subnet",),
        {"aws_s3_bucket": ("reads_from", "reads_writes", "writes_to"), "aws_sqs_queue": ("publishes_to",)},
    ),
    "aws_s3_bucket": kind("aws_s3_bucket"),
    "aws_sqs_queue": kind("aws_sqs_queue", connections={"aws_lambda_function": ("triggers",)}),
}


def node(
    node_id: UUID, handle: str, type_key: str, parent: UUID | None = None, **overrides: Any
) -> GraphNode:
    return GraphNode(node_id, handle, handle, type_key, parent, overrides, {}, "active")


GRAPH = GraphSnapshot(
    architecture_id=uuid4(),
    revision=3,
    nodes={
        VPC: node(VPC, "main", "aws_vpc"),
        SUBNET: node(SUBNET, "private-a", "aws_subnet", VPC),
        FN: node(FN, "orders", "aws_lambda_function", SUBNET, memory_size=512),
        BUCKET: node(BUCKET, "invoices", "aws_s3_bucket"),
    },
    edges={EDGE: GraphEdge(EDGE, FN, BUCKET, "writes_to")},
)


def run(*actions: c.Action) -> c.Translation:
    return c.translate(list(actions), GRAPH, KINDS)


def codes(result: c.Translation) -> list[str]:
    return [issue["code"] for issue in result.issues]


def test_add_with_refs_auto_handle_and_position() -> None:
    result = run(
        c.AddAction(kind="aws_subnet", ref="s", parent=str(VPC)),
        c.AddAction(
            kind="aws_lambda_function",
            ref="f",
            parent="s",
            config={"memory_size": 1024, "timeout": None},
            position=Placement(x=10, y=20),
        ),
        c.AddAction(kind="aws_lambda_function", ref="g", parent="s"),
    )
    assert result.issues == []
    subnet, fn, other = (op["component"] for op in result.ops)
    assert subnet == {
        "tempId": "ui-s",
        "handle": "subnet-1",
        "kind": "aws_subnet",
        "overrides": {},
        "parentId": str(VPC),
    }
    assert (
        fn["parentId"] == "ui-s"
        and fn["overrides"] == {"memory_size": 1024}
        and fn["handle"] == "lambda-function-1"
    )
    assert other["handle"] == "lambda-function-2"
    assert result.placements == [("ui-f", Placement(x=10, y=20), 1)]
    assert result.refs == {"s": "ui-s", "f": "ui-f", "g": "ui-g"}


def test_refs_may_be_used_before_they_are_declared() -> None:
    result = run(
        c.MoveAction(component=str(FN), parent="s"), c.AddAction(kind="aws_subnet", ref="s", parent=str(VPC))
    )
    assert result.issues == []
    assert result.ops[0] == {"op": "component.reparent", "targetId": str(FN), "parentId": "ui-s"}


def test_update_sets_and_unsets_and_renames() -> None:
    result = run(
        c.UpdateAction(
            component=str(FN),
            config={"memory_size": 2048, "timeout": None, "a/b": 1},
            name="Orders",
            handle="orders-api",
        )
    )
    assert result.ops == [
        {"op": "component.update", "targetId": str(FN), "path": "/overrides/a~1b", "value": 1},
        {"op": "component.update", "targetId": str(FN), "path": "/overrides/memory_size", "value": 2048},
        {"op": "component.update", "targetId": str(FN), "path": "/overrides/timeout", "unset": True},
        {"op": "component.update", "targetId": str(FN), "path": "/name", "value": "Orders"},
        {"op": "component.update", "targetId": str(FN), "path": "/handle", "value": "orders-api"},
    ]
    assert result.op_actions == [0, 0, 0, 0, 0]


def test_connect_defaults_a_single_intent_and_requires_a_choice_otherwise() -> None:
    queue = c.AddAction(kind="aws_sqs_queue", ref="q")
    ok = run(queue, c.ConnectAction(source=str(FN), target="q", ref="e1"))
    assert ok.ops[1]["edge"] == {
        "fromId": str(FN),
        "toId": "ui-q",
        "intent": "publishes_to",
        "tempId": "ui-e1",
    }

    ambiguous = run(c.ConnectAction(source=str(FN), target=str(BUCKET)))
    assert codes(ambiguous) == [c.INTENT_REQUIRED]
    assert ambiguous.issues[0]["fix"] == {"choices": ["reads_from", "reads_writes", "writes_to"]}

    chosen = run(
        c.ConnectAction(source=str(FN), target=str(BUCKET), intent="reads_from", actions=("s3:GetObject",))
    )
    assert chosen.ops[0]["edge"]["actions"] == ["s3:GetObject"]


def test_invalid_edges_and_unknowns_are_reported_per_action() -> None:
    result = run(
        c.ConnectAction(source=str(BUCKET), target=str(FN)),
        c.UpdateAction(component=str(uuid4()), config={"x": 1}),
        c.DisconnectAction(connection=str(uuid4())),
        c.AddAction(kind="aws_mainframe"),
        c.UpdateAction(component=str(FN)),
        c.AddAction(kind="aws_s3_bucket", ref="dup"),
        c.AddAction(kind="aws_s3_bucket", ref="dup"),
    )
    assert [(issue["actionIndex"], issue["code"]) for issue in result.issues] == [
        (6, c.DUPLICATE_REF),
        (0, c.INVALID_EDGE),
        (1, c.UNKNOWN_COMPONENT),
        (2, c.UNKNOWN_CONNECTION),
        (3, c.UNKNOWN_KIND),
        (4, c.EMPTY_ACTION),
    ]


def test_remove_with_children_and_disconnect() -> None:
    plain = run(c.RemoveAction(component=str(SUBNET)), c.DisconnectAction(connection=str(EDGE)))
    assert [op["op"] for op in plain.ops] == ["component.remove", "edge.remove"]
    cascade = run(c.RemoveAction(component=str(VPC), with_children=True))
    assert sorted(op["targetId"] for op in cascade.ops) == sorted([str(VPC), str(SUBNET), str(FN)])


def test_position_only_produces_no_ops() -> None:
    result = run(c.PositionAction(component=str(FN), placement=Placement(x=1, y=2, pinned=False)))
    assert result.ops == [] and result.placements == [(str(FN), Placement(x=1, y=2, pinned=False), 0)]


def test_update_or_remove_of_a_same_batch_add_is_refused() -> None:
    result = run(c.AddAction(kind="aws_s3_bucket", ref="b"), c.UpdateAction(component="b", config={"x": 1}))
    assert codes(result) == [c.UNKNOWN_COMPONENT]


def test_every_op_is_a_valid_warehouse_change_op() -> None:
    result = run(
        c.AddAction(kind="aws_subnet", ref="s", parent=str(VPC), config={"cidr_block": "10.0.9.0/24"}),
        c.AddAction(kind="aws_sqs_queue", ref="q"),
        c.UpdateAction(component=str(FN), config={"memory_size": 2048, "timeout": None}),
        c.MoveAction(component=str(FN), parent="s"),
        c.ConnectAction(source=str(FN), target="q", ref="e"),
        c.DisconnectAction(connection=str(EDGE)),
        c.RemoveAction(component=str(BUCKET)),
    )
    assert result.issues == []
    parsed = OPS.validate_python([decode_public_ids(op) for op in result.ops])
    assert len(parsed) == len(result.ops) == 8


@pytest.mark.parametrize("handle", [None, "custom-name"])
def test_handles_never_collide_with_existing_ones(handle: str | None) -> None:
    graph = GraphSnapshot(
        GRAPH.architecture_id, 1, {BUCKET: node(BUCKET, "s3-bucket-1", "aws_s3_bucket")}, {}
    )
    result = c.translate([c.AddAction(kind="aws_s3_bucket", handle=handle)], graph, KINDS)
    assert result.ops[0]["component"]["handle"] == (handle or "s3-bucket-2")

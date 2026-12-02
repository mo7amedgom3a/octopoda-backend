"""Backend-owned SDUI geometry: packing, containment, pinning and determinism."""

from dataclasses import replace
from uuid import uuid4

from app.core.ids import IdPrefix, encode
from app.modules.ui_schema.application.auto_layout import resolve_layout
from app.modules.ui_schema.application.view_models import build_auto_components
from app.modules.ui_schema.ports.outbound import (
    GraphNode,
    GraphSnapshot,
    KindView,
    LayoutView,
)


def kind(type_key: str, *, container: bool = False, size=(200.0, 72.0)) -> KindView:
    return KindView(
        type_key=type_key,
        display_name=type_key,
        shape="container" if container else "node",
        icon_url=None,
        is_container=container,
        defaults={},
        json_schema={"type": "object"},
        ui_hints={
            "shape": "container" if container else "node",
            "defaultSize": {"width": size[0], "height": size[1]},
        },
    )


def node(handle: str, type_key: str, *, parent: GraphNode | None = None) -> GraphNode:
    return GraphNode(
        id=uuid4(),
        handle=handle,
        name=handle,
        kind=type_key,
        parent_id=parent.id if parent is not None else None,
        overrides={},
        injected={},
        lifecycle="active",
    )


def graph(*nodes: GraphNode, revision: int = 1) -> GraphSnapshot:
    return GraphSnapshot(
        architecture_id=uuid4(),
        revision=revision,
        nodes={item.id: item for item in nodes},
        edges={},
    )


def layout_for(**nodes: dict) -> LayoutView:
    return LayoutView(nodes=nodes, edges={}, viewport={}, revision=7)


def rect(node, items) -> tuple[float, float, float, float]:
    found = items[node.id]
    return (found.absolute.x, found.absolute.y, found.size.width, found.size.height)


def overlaps(a, b) -> bool:
    return not (a[0] + a[2] <= b[0] or b[0] + b[2] <= a[0] or a[1] + a[3] <= b[1] or b[1] + b[3] <= a[1])


def test_unplaced_roots_are_packed_without_overlap() -> None:
    nodes = [node("a", "aws_s3_bucket"), node("b", "aws_s3_bucket"), node("c", "aws_s3_bucket")]
    result = resolve_layout(graph(*nodes), {"aws_s3_bucket": kind("aws_s3_bucket")}, None)

    rects = [rect(item, result.nodes) for item in nodes]
    assert len({round(item[0], 2) for item in rects}) == 3
    for index, first in enumerate(rects):
        for second in rects[index + 1 :]:
            assert not overlaps(first, second)
    assert result.layout_hash.startswith("sha256:")


def test_container_padding_contains_children_and_expands() -> None:
    vpc = node("vpc", "aws_vpc")
    subnet = node("subnet", "aws_subnet", parent=vpc)
    api = node("api", "aws_lambda_function", parent=subnet)
    kinds = {
        "aws_vpc": kind("aws_vpc", container=True, size=(360.0, 240.0)),
        "aws_subnet": kind("aws_subnet", container=True, size=(280.0, 180.0)),
        "aws_lambda_function": kind("aws_lambda_function"),
    }

    result = resolve_layout(graph(vpc, subnet, api), kinds, None)

    vpc_box = rect(vpc, result.nodes)
    subnet_box = rect(subnet, result.nodes)
    api_box = rect(api, result.nodes)
    assert subnet_box[0] >= vpc_box[0] and subnet_box[1] >= vpc_box[1]
    assert subnet_box[0] + subnet_box[2] <= vpc_box[0] + vpc_box[2]
    assert subnet_box[1] + subnet_box[3] <= vpc_box[1] + vpc_box[3]
    assert api_box[0] >= subnet_box[0] and api_box[1] >= subnet_box[1]
    assert result.nodes[vpc.id].size.width >= 360
    assert result.nodes[vpc.id].padding.top == 48
    assert result.nodes[vpc.id].margin == 24


def test_pinned_position_and_size_are_preserved() -> None:
    node_a = node("a", "aws_s3_bucket")
    node_b = node("b", "aws_s3_bucket")
    layout = layout_for(
        **{
            encode(IdPrefix.COMPONENT, node_a.id): {
                "position": {"x": 100, "y": 50},
                "size": {"width": 300, "height": 100},
                "pinned": True,
            }
        }
    )
    result = resolve_layout(graph(node_a, node_b), {"aws_s3_bucket": kind("aws_s3_bucket")}, layout)
    found = result.nodes[node_a.id]
    assert found.position.x == 100 and found.position.y == 50
    assert found.size.width == 300 and found.size.height == 100
    assert found.pinned and found.source == "stored"


def test_auto_margin_and_padding_can_be_disabled() -> None:
    container = node("vpc", "aws_vpc")
    child = node("child", "aws_lambda_function", parent=container)
    layout = layout_for(
        **{encode(IdPrefix.COMPONENT, container.id): {"spacing": {"autoMargin": False, "autoPadding": False}}}
    )
    result = resolve_layout(
        graph(container, child),
        {
            "aws_vpc": kind("aws_vpc", container=True, size=(360.0, 240.0)),
            "aws_lambda_function": kind("aws_lambda_function"),
        },
        layout,
    )
    assert result.nodes[container.id].margin == 0
    assert result.nodes[container.id].padding.top == 0
    assert result.nodes[child.id].absolute.x == 0
    assert result.nodes[child.id].absolute.y == 0


def test_components_serialize_backend_layout_fields() -> None:
    item = node("bucket", "aws_s3_bucket")
    components, result = build_auto_components(graph(item), {"aws_s3_bucket": kind("aws_s3_bucket")}, None)
    ui = components[0]["ui"]
    assert ui["absolutePosition"] == {"x": 0.0, "y": 0.0}
    assert ui["layout"]["margin"] == 24
    assert ui["layout"]["padding"] == {"top": 0, "right": 0, "bottom": 0, "left": 0}
    assert ui["layout"]["source"] == "auto"
    assert result.layout_hash


def test_hash_is_stable_and_changes_with_layout_revision() -> None:
    item = node("bucket", "aws_s3_bucket")
    first = resolve_layout(graph(item), {"aws_s3_bucket": kind("aws_s3_bucket")}, None)
    second = resolve_layout(graph(item), {"aws_s3_bucket": kind("aws_s3_bucket")}, None)
    assert first.layout_hash == second.layout_hash

    changed = resolve_layout(graph(item), {"aws_s3_bucket": kind("aws_s3_bucket")}, layout_for())
    assert changed.layout_hash != first.layout_hash


def test_many_nested_children_do_not_overlap() -> None:
    vpc = node("vpc", "aws_vpc")
    children = [node(f"subnet-{index}", "aws_subnet", parent=vpc) for index in range(6)]
    grandchildren = [
        node(f"lambda-{index}", "aws_lambda_function", parent=child) for index, child in enumerate(children)
    ]
    kinds = {
        "aws_vpc": kind("aws_vpc", container=True, size=(360.0, 240.0)),
        "aws_subnet": kind("aws_subnet", container=True, size=(220.0, 160.0)),
        "aws_lambda_function": kind("aws_lambda_function"),
    }

    result = resolve_layout(graph(vpc, *children, *grandchildren), kinds, None)

    subnet_boxes = [rect(child, result.nodes) for child in children]
    for index, first in enumerate(subnet_boxes):
        for second in subnet_boxes[index + 1 :]:
            assert not overlaps(first, second)
    vpc_box = rect(vpc, result.nodes)
    for box in subnet_boxes:
        assert box[0] >= vpc_box[0]
        assert box[1] >= vpc_box[1]
        assert box[0] + box[2] <= vpc_box[0] + vpc_box[2]
        assert box[1] + box[3] <= vpc_box[1] + vpc_box[3]


def test_pinned_overlap_is_reported_but_not_moved() -> None:
    first = node("a", "aws_s3_bucket")
    second = node("b", "aws_s3_bucket")
    layout = layout_for(
        **{
            encode(IdPrefix.COMPONENT, first.id): {
                "position": {"x": 0, "y": 0},
                "size": {"width": 200, "height": 72},
                "pinned": True,
            },
            encode(IdPrefix.COMPONENT, second.id): {
                "position": {"x": 20, "y": 10},
                "size": {"width": 200, "height": 72},
                "pinned": True,
            },
        }
    )
    result = resolve_layout(graph(first, second), {"aws_s3_bucket": kind("aws_s3_bucket")}, layout)
    assert result.nodes[first.id].position.x == 0
    assert result.nodes[second.id].position.x == 20
    assert any(item["code"] == "UI_LAYOUT_PINNED_OVERLAP" for item in result.diagnostics)


def test_orphan_is_a_root_and_reported() -> None:
    orphan = GraphNode(
        id=uuid4(),
        handle="orphan",
        name="orphan",
        kind="aws_s3_bucket",
        parent_id=uuid4(),
        overrides={},
        injected={},
        lifecycle="active",
    )
    result = resolve_layout(graph(orphan), {"aws_s3_bucket": kind("aws_s3_bucket")}, None)
    assert result.nodes[orphan.id].absolute.x == 0
    assert any(item["code"] == "UI_LAYOUT_ORPHAN" for item in result.diagnostics)


def test_large_flat_graph_is_bounded_and_packed() -> None:
    nodes = [node(f"bucket-{index:03d}", "aws_s3_bucket") for index in range(200)]
    result = resolve_layout(
        graph(*nodes),
        {"aws_s3_bucket": kind("aws_s3_bucket")},
        None,
        max_nodes=200,
    )
    assert len(result.nodes) == 200
    rects = [rect(item, result.nodes) for item in nodes]
    for index, first in enumerate(rects[:50]):
        for second in rects[index + 1 : index + 20]:
            assert not overlaps(first, second)


def test_node_limit_is_reported() -> None:
    nodes = [node("a", "aws_s3_bucket"), node("b", "aws_s3_bucket"), node("c", "aws_s3_bucket")]
    result = resolve_layout(graph(*nodes), {"aws_s3_bucket": kind("aws_s3_bucket")}, None, max_nodes=2)
    assert len(result.nodes) == 2
    assert any(item["code"] == "UI_LAYOUT_TOO_MANY_NODES" for item in result.diagnostics)


def test_pure_parent_cycle_is_reported() -> None:
    first = node("a", "aws_s3_bucket")
    second = node("b", "aws_s3_bucket")
    first = replace(first, parent_id=second.id)
    second = replace(second, parent_id=first.id)
    result = resolve_layout(graph(first, second), {"aws_s3_bucket": kind("aws_s3_bucket")}, None)
    assert result.nodes == {}
    assert any(item["code"] == "UI_LAYOUT_CYCLE" for item in result.diagnostics)


def test_children_of_a_non_container_are_placed_beside_it() -> None:
    """RDS lives inside a DB subnet group, which is a card, not a frame. The instance must still
    get a real box in the nearest container (it used to fall back to 0,0 with a cycle error)."""
    vpc = node("vpc", "aws_vpc")
    subnet = node("private", "aws_subnet", parent=vpc)
    group = node("db-subnets", "aws_db_subnet_group", parent=subnet)
    db = node("orders-db", "aws_db_instance", parent=group)
    kinds = {
        "aws_vpc": kind("aws_vpc", container=True, size=(320.0, 200.0)),
        "aws_subnet": kind("aws_subnet", container=True, size=(280.0, 160.0)),
        "aws_db_subnet_group": kind("aws_db_subnet_group"),
        "aws_db_instance": kind("aws_db_instance", size=(220.0, 76.0)),
    }
    result = resolve_layout(graph(vpc, subnet, group, db), kinds, None)

    assert db.id in result.nodes
    assert not [d for d in result.diagnostics if d["code"] == "UI_LAYOUT_CYCLE"]
    sub, grp, inst = (rect(item, result.nodes) for item in (subnet, group, db))
    assert not overlaps(grp, inst)
    # Inside the subnet's frame.
    assert sub[0] <= inst[0] and inst[0] + inst[2] <= sub[0] + sub[2]
    assert sub[1] <= inst[1] and inst[1] + inst[3] <= sub[1] + sub[3]
    # `position` stays relative to its real parent (the subnet group card).
    placed = result.nodes[db.id]
    parent = result.nodes[group.id]
    assert placed.position.x == placed.absolute.x - parent.absolute.x
    assert placed.position.y == placed.absolute.y - parent.absolute.y

"""View-model builder: nesting, effective config, layout fallbacks and the form schema."""

from uuid import uuid4

from app.core.ids import IdPrefix, encode
from app.modules.ui_schema.application.form_schema import build_form_schema
from app.modules.ui_schema.application.view_models import (
    DEFAULT_SIZE,
    build_components,
    build_connections,
    effective_resource,
)
from app.modules.ui_schema.ports.outbound import (
    GraphEdge,
    GraphNode,
    GraphSnapshot,
    KindView,
    LayoutView,
)

VPC_HINTS = {
    "shape": "container",
    "defaultSize": {"width": 360.0, "height": 240.0},
    "color": {"background": "#E7F0FF", "border": "#2E6BE6"},
    "fields": {"cidr_block": {"label": "CIDR block"}},
    "fieldOrder": ["cidr_block"],
    "groups": [],
}


def _kind(
    type_key: str,
    *,
    shape: str = "node",
    container: bool = False,
    defaults: dict | None = None,
) -> KindView:
    return KindView(
        type_key=type_key,
        display_name=type_key,
        shape=shape,
        icon_url=f"https://cdn.example/icons/{type_key}.svg",
        is_container=container,
        defaults=defaults or {},
        json_schema={"type": "object"},
        ui_hints={
            "shape": shape,
            "defaultSize": {"width": 200.0, "height": 72.0},
            **({"color": {}} if container else {}),
        },
    )


def _node(handle: str, kind: str, *, parent=None, overrides=None, injected=None) -> GraphNode:
    return GraphNode(
        id=uuid4(),
        handle=handle,
        name=handle,
        kind=kind,
        parent_id=parent.id if parent is not None else None,
        overrides=overrides or {},
        injected=injected or {},
        lifecycle="active",
    )


def _graph(nodes: list[GraphNode], edges: list[GraphEdge] | None = None) -> GraphSnapshot:
    return GraphSnapshot(
        architecture_id=uuid4(),
        revision=4,
        nodes={node.id: node for node in nodes},
        edges={edge.id: edge for edge in edges or []},
    )


def test_vpc_lists_its_subnets_as_children() -> None:
    vpc = _node("orders-vpc", "aws_vpc")
    subnet = _node("private-a", "aws_subnet", parent=vpc)
    api = _node("orders-api", "aws_lambda_function", parent=subnet)

    components = build_components(
        _graph([vpc, subnet, api]),
        {
            "aws_vpc": _kind("aws_vpc"),
            "aws_subnet": _kind("aws_subnet"),
            "aws_lambda_function": _kind("aws_lambda_function"),
        },
        None,
    )

    by_handle = {component["handle"]: component for component in components}
    assert by_handle["orders-vpc"]["children"]["childIds"] == [by_handle["private-a"]["id"]]
    assert by_handle["private-a"]["parent"] == {"parentId": by_handle["orders-vpc"]["id"]}
    assert by_handle["orders-vpc"]["parent"] is None
    assert by_handle["orders-api"]["children"] is None


def test_component_without_layout_gets_the_catalog_default_size() -> None:
    node = _node("orders-vpc", "aws_vpc")
    components = build_components(_graph([node]), {"aws_vpc": _kind("aws_vpc")}, None)
    assert components[0]["ui"]["size"] == {"width": 200.0, "height": 72.0}
    assert components[0]["ui"]["position"] == {"x": 0.0, "y": 0.0}


def test_layout_overrides_position_and_size() -> None:
    node = _node("orders-vpc", "aws_vpc")
    layout = LayoutView(
        nodes={
            encode(IdPrefix.COMPONENT, node.id): {
                "position": {"x": 12, "y": 34},
                "size": {"width": 500, "height": 400},
                "spacing": {"autoMargin": False},
            }
        },
        edges={},
        viewport={"zoom": 2},
    )

    component = build_components(_graph([node]), {"aws_vpc": _kind("aws_vpc")}, layout)[0]

    assert component["ui"]["position"] == {"x": 12, "y": 34}
    assert component["ui"]["size"] == {"width": 500, "height": 400}
    assert component["ui"]["layout"] == {"autoMargin": False, "autoPadding": True}


def test_effective_resource_is_defaults_plus_overrides_plus_injected() -> None:
    node = _node("db", "aws_db_instance", overrides={"multi_az": False}, injected={"vpc_id": "vpc-1"})
    kind = _kind("aws_db_instance", defaults={"engine": "postgres", "multi_az": True})

    assert effective_resource(node, kind) == {
        "engine": "postgres",
        "multi_az": False,
        "vpc_id": "vpc-1",
    }


def test_unknown_kind_falls_back_to_a_node_with_default_size() -> None:
    component = build_components(_graph([_node("mystery", "aws_unknown")]), {}, None)[0]
    assert component["type"] == "node"
    assert component["ui"]["size"] == DEFAULT_SIZE
    assert component["iconUrl"] is None


def test_connections_carry_public_ids_and_a_label() -> None:
    api = _node("orders-api", "aws_lambda_function")
    bucket = _node("invoices", "aws_s3_bucket")
    edge = GraphEdge(id=uuid4(), from_id=api.id, to_id=bucket.id, intent="writes_to")

    connections = build_connections(_graph([api, bucket], [edge]))

    assert connections[0]["fromId"].startswith("cmp_")
    assert connections[0]["toId"].startswith("cmp_")
    assert connections[0]["label"] == "writes_to"


def test_form_schema_merges_json_schema_and_hints() -> None:
    kind = KindView(
        type_key="aws_vpc",
        display_name="VPC",
        shape="container",
        icon_url="https://cdn.example/vpc.svg",
        is_container=True,
        defaults={"enable_dns_support": True},
        json_schema={"type": "object", "properties": {"cidr_block": {"type": "string"}}},
        ui_hints={**VPC_HINTS, "fields": {"cidr_block": {"label": "CIDR block", "widget": "text"}}},
    )

    schema = build_form_schema(kind)

    assert schema["typeKey"] == "aws_vpc"
    assert schema["jsonSchema"]["properties"]["cidr_block"]["type"] == "string"
    assert schema["fields"]["cidr_block"]["widget"] == "text"
    assert schema["fieldOrder"] == ["cidr_block"]
    assert schema["defaults"] == {"enable_dns_support": True}

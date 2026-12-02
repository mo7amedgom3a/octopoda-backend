"""Plan builder: temp ids, ordering, pointer edits, soft delete and content addressing."""

import json
from uuid import uuid4

import pytest

from app.modules.warehouse.domain.change_set.envelope import canonical_hash
from app.modules.warehouse.domain.change_set.pipeline import (
    build_plan,
    content_document,
    graph_hash,
    semantic_hash,
)
from app.modules.warehouse.domain.exceptions import PlanError
from app.modules.warehouse.domain.value_objects import ChangeOrigin, GraphSubject, Lifecycle
from app.shared.vocabulary import Intent
from tests.unit.warehouse_factories import (
    ARCHITECTURE_ID,
    BUCKET,
    LAMBDA,
    ORG_ID,
    ROLE,
    SUBNET,
    VPC,
    component,
    connection,
    live,
    ops,
    source,
)

REVISION = 2


def _plan(change_ops, graph=None):
    return build_plan(
        change_ops,
        graph or live(),
        revision=REVISION,
        org_id=ORG_ID,
        architecture_id=ARCHITECTURE_ID,
    )


def _five_op_payload() -> list[dict]:
    return [
        {"op": "component.add", "component": {"tempId": "vpc", "handle": "orders-vpc", "kind": VPC}},
        {
            "op": "component.add",
            "component": {"tempId": "subnet", "handle": "private-a", "kind": SUBNET, "parentId": "vpc"},
        },
        {
            "op": "component.add",
            "component": {"tempId": "api", "handle": "orders-api", "kind": LAMBDA, "parentId": "subnet"},
        },
        {"op": "component.add", "component": {"tempId": "bucket", "handle": "invoices", "kind": BUCKET}},
        {
            "op": "edge.add",
            "edge": {
                "tempId": "e1",
                "fromId": "api",
                "toId": "bucket",
                "intent": "writes_to",
            },
        },
    ]


# --- temp ids ----------------------------------------------------------------------------------


def test_temp_id_parent_is_resolved() -> None:
    plan = _plan(ops(*_five_op_payload()))

    subnet = next(item for item in plan.components.values() if item.handle == "private-a")
    vpc = next(item for item in plan.components.values() if item.handle == "orders-vpc")
    api = next(item for item in plan.components.values() if item.handle == "orders-api")

    assert subnet.parent_id == vpc.id
    assert api.parent_id == subnet.id


def test_temp_id_owner_is_resolved() -> None:
    plan = _plan(
        ops(
            {
                "op": "component.add",
                "component": {
                    "tempId": "fn",
                    "handle": "orders",
                    "kind": LAMBDA,
                    "overrides": {"function_name": "orders", "role": "x"},
                },
            },
            {"op": "component.add", "component": {"handle": "orders-role", "kind": ROLE, "ownedById": "fn"}},
        )
    )

    fn = next(item for item in plan.components.values() if item.handle == "orders")
    role = next(item for item in plan.components.values() if item.handle == "orders-role")
    assert role.owned_by_id == fn.id
    assert content_document(role)["ownedById"] == str(fn.id)


def test_id_map_keys_components_and_connections() -> None:
    plan = _plan(ops(*_five_op_payload()))

    assert set(plan.id_map) == {"vpc", "subnet", "api", "bucket", "e1"}
    assert plan.id_map["vpc"][0] is GraphSubject.COMPONENT
    assert plan.id_map["e1"][0] is GraphSubject.CONNECTION
    assert plan.id_map["e1"][1] == next(iter(plan.connections))


def test_edge_before_its_endpoints_still_resolves() -> None:
    payload = _five_op_payload()
    reordered = [payload[4], *payload[:4]]

    plan = _plan(ops(*reordered))

    edge = next(iter(plan.connections.values()))
    api = next(item for item in plan.components.values() if item.handle == "orders-api")
    bucket = next(item for item in plan.components.values() if item.handle == "invoices")
    assert edge.from_component_id == api.id
    assert edge.to_component_id == bucket.id


def test_duplicate_temp_id_is_rejected() -> None:
    with pytest.raises(PlanError) as caught:
        _plan(
            ops(
                {"op": "component.add", "component": {"tempId": "x", "handle": "a", "kind": VPC}},
                {"op": "component.add", "component": {"tempId": "x", "handle": "b", "kind": VPC}},
            )
        )
    assert caught.value.path == "/ops/1/component/tempId"


def test_unknown_temp_id_is_rejected() -> None:
    with pytest.raises(PlanError):
        _plan(
            ops(
                {
                    "op": "component.add",
                    "component": {"handle": "child", "kind": SUBNET, "parentId": "missing"},
                }
            )
        )


def test_client_supplied_id_is_rejected() -> None:
    with pytest.raises(PlanError):
        _plan(
            ops(
                {
                    "op": "component.add",
                    "component": {"id": str(uuid4()), "handle": "a", "kind": VPC},
                }
            )
        )


# --- updates -----------------------------------------------------------------------------------


def test_update_writes_a_nested_override() -> None:
    vpc = component("orders-vpc", type_key=VPC, overrides={"cidr_block": "10.0.0.0/16"})
    plan = _plan(
        ops(
            {
                "op": "component.update",
                "targetId": str(vpc.id),
                "path": "/overrides/multi_az",
                "value": True,
            }
        ),
        live([vpc]),
    )

    updated = plan.components[vpc.id]
    assert updated.overrides == {"cidr_block": "10.0.0.0/16", "multi_az": True}
    assert plan.touched_paths[0].path == "/overrides/multi_az"


def test_update_unsets_a_path() -> None:
    vpc = component("orders-vpc", type_key=VPC, overrides={"cidr_block": "10.0.0.0/16", "x": 1})
    plan = _plan(
        ops(
            {
                "op": "component.update",
                "targetId": str(vpc.id),
                "path": "/overrides/x",
                "unset": True,
            }
        ),
        live([vpc]),
    )
    assert plan.components[vpc.id].overrides == {"cidr_block": "10.0.0.0/16"}


def test_update_previous_mismatch_is_rejected() -> None:
    vpc = component("orders-vpc", type_key=VPC, overrides={"multi_az": True})
    with pytest.raises(PlanError):
        _plan(
            ops(
                {
                    "op": "component.update",
                    "targetId": str(vpc.id),
                    "path": "/overrides/multi_az",
                    "value": False,
                    "previous": False,
                }
            ),
            live([vpc]),
        )


def test_update_rejects_parent_id_as_a_field() -> None:
    vpc = component("orders-vpc", type_key=VPC)
    subnet = component("private-a", type_key=SUBNET, parent=vpc)
    with pytest.raises(PlanError) as caught:
        _plan(
            ops(
                {
                    "op": "component.update",
                    "targetId": str(subnet.id),
                    "path": "/parentId",
                    "value": None,
                }
            ),
            live([vpc, subnet]),
        )
    assert "reparent" in caught.value.message


def test_setting_the_same_value_creates_no_change() -> None:
    vpc = component("orders-vpc", type_key=VPC, overrides={"cidr_block": "10.0.0.0/16"})
    plan = _plan(
        ops(
            {
                "op": "component.update",
                "targetId": str(vpc.id),
                "path": "/overrides/cidr_block",
                "value": "10.0.0.0/16",
            }
        ),
        live([vpc]),
    )
    assert plan.components == {}


# --- removal -----------------------------------------------------------------------------------


def test_removing_a_component_soft_deletes_its_edges() -> None:
    vpc = component("orders-vpc", type_key=VPC)
    subnet = component("private-a", type_key=SUBNET, parent=vpc)
    api = component("orders-api", type_key=LAMBDA, parent=subnet)
    bucket = component("invoices", type_key=BUCKET)
    edge = connection(api, bucket)
    unrelated = connection(subnet, bucket, intent=Intent.READS_FROM)

    plan = _plan(
        ops({"op": "component.remove", "targetId": str(api.id)}),
        live([vpc, subnet, api, bucket], [edge, unrelated]),
    )

    removed = plan.components[api.id]
    assert removed.lifecycle == Lifecycle.DELETED
    assert removed.deleted_at is not None
    assert plan.removed_component_ids == [api.id]
    assert plan.connections[edge.id].lifecycle == Lifecycle.DELETED
    assert unrelated.id not in plan.connections


def test_reparent_moves_the_component() -> None:
    vpc = component("orders-vpc", type_key=VPC)
    other = component("other-vpc", type_key=VPC)
    subnet = component("private-a", type_key=SUBNET, parent=vpc)

    plan = _plan(
        ops({"op": "component.reparent", "targetId": str(subnet.id), "parentId": str(other.id)}),
        live([vpc, other, subnet]),
    )

    assert plan.components[subnet.id].parent_id == other.id
    assert plan.touched_paths[0].path == "/parentId"


def test_reparent_into_a_component_added_in_the_same_change_set() -> None:
    """A `.octo` edit can move a component into a container declared in the same edit."""
    vpc = component("orders-vpc", type_key=VPC)
    subnet = component("private-a", type_key=SUBNET, parent=vpc)

    plan = _plan(
        ops(
            {"op": "component.reparent", "targetId": str(subnet.id), "parentId": "new-vpc"},
            {"op": "component.add", "component": {"tempId": "new-vpc", "handle": "next-vpc", "kind": VPC}},
        ),
        live([vpc, subnet]),
    )

    added = next(item for item in plan.components.values() if item.handle == "next-vpc")
    assert plan.components[subnet.id].parent_id == added.id


def test_retype_classifies_a_generic_component_in_place() -> None:
    """A7: a `generic` import becomes a catalog kind; id, handle, overrides and edges stay."""
    imported = component("orders-bucket", type_key="generic", overrides={"bucket": "orders"})
    plan = _plan(
        ops({"op": "component.retype", "targetId": str(imported.id), "kind": BUCKET, "previous": "generic"}),
        live([imported]),
    )
    retyped = plan.components[imported.id]
    assert retyped.resource_type_key == BUCKET
    assert retyped.handle == "orders-bucket" and retyped.overrides == imported.overrides
    assert plan.touched_paths[0].path == "/kind"


def test_retype_checks_the_previous_kind() -> None:
    imported = component("orders-bucket", type_key=BUCKET)
    with pytest.raises(PlanError):
        _plan(
            ops(
                {
                    "op": "component.retype",
                    "targetId": str(imported.id),
                    "kind": LAMBDA,
                    "previous": "generic",
                }
            ),
            live([imported]),
        )


# --- content addressing ------------------------------------------------------------------------


def test_content_hash_survives_a_json_round_trip() -> None:
    vpc = component("orders-vpc", type_key=VPC, overrides={"cidr_block": "10.0.0.0/16", "n": 3})
    document = content_document(vpc)

    echoed = json.loads(json.dumps(document))

    assert semantic_hash(vpc) == semantic_hash(vpc.model_copy(update={"overrides": echoed["overrides"]}))


def test_content_hash_ignores_revision_numbers_and_timestamps() -> None:
    first = component("orders-vpc", type_key=VPC, revision=1)
    second = component("orders-vpc", type_key=VPC, revision=9)
    assert semantic_hash(first) == semantic_hash(second)
    assert first.id != second.id
    assert semantic_hash(first) != semantic_hash(
        component("orders-vpc", type_key=VPC, overrides={"cidr_block": "10.0.0.0/16"})
    )


def test_graph_hash_is_order_independent_and_revision_sensitive() -> None:
    vpc = component("orders-vpc", type_key=VPC)
    subset = component("private-b", type_key=SUBNET, parent=vpc)
    first = graph_hash({vpc.id: vpc, subset.id: subset}, {})
    second = graph_hash({subset.id: subset, vpc.id: vpc}, {})
    assert first == second

    moved = subset.model_copy(update={"current_revision_id": uuid4()})
    assert graph_hash({vpc.id: vpc, subset.id: moved}, {}) != first


def test_canonical_hash_changes_when_the_body_changes() -> None:
    request = ops(*_five_op_payload())
    first = canonical_hash(base_revision=0, source=source(), origin=ChangeOrigin.DSL, ops=request)
    again = canonical_hash(base_revision=0, source=source(), origin=ChangeOrigin.DSL, ops=request)
    different = canonical_hash(base_revision=1, source=source(), origin=ChangeOrigin.DSL, ops=request)
    imported = canonical_hash(base_revision=0, source=source(), origin=ChangeOrigin.IMPORT, ops=request)

    assert first == again
    assert first != different
    assert first != imported

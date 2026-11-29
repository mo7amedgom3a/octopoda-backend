"""Restore builder: manifest documents → ops that a proposal can carry."""

from uuid import uuid4

from app.modules.versions.application.restore import build_restore_ops
from app.modules.versions.ports.outbound import CurrentGraph, GraphEdge, GraphNode, RevisionDoc


def _component(handle: str, **overrides: object) -> dict:
    document = {
        "handle": handle,
        "name": handle,
        "kind": "aws_vpc",
        "canonicalKind": "virtual_network",
        "parentId": None,
        "ownedById": None,
        "overrides": {},
        "tags": {},
        "ownership": None,
        "sourceRefs": [],
        "extensions": {},
        "lifecycle": "active",
    }
    document.update(overrides)
    return document


def _edge(source: dict, target: dict, **overrides: object) -> dict:
    document = {
        "fromId": str(source["id"]),
        "toId": str(target["id"]),
        "intent": "writes_to",
        "protocol": None,
        "port": None,
        "actions": [],
        "config": {},
        "lifecycle": "active",
    }
    document.update(overrides)
    return document


def _graph(components: list[dict], connections: list[dict] | None = None) -> CurrentGraph:
    return CurrentGraph(
        architecture_id=uuid4(),
        revision=3,
        components={
            item["id"]: GraphNode(
                id=item["id"],
                revision_id=item.get("revision", uuid4()),
                document={key: value for key, value in item.items() if key not in ("id", "revision")},
            )
            for item in components
        },
        connections={
            item["id"]: GraphEdge(
                id=item["id"],
                revision_id=item.get("revision", uuid4()),
                document={key: value for key, value in item.items() if key not in ("id", "revision")},
            )
            for item in connections or []
        },
    )


def _docs(components: list[dict], connections: list[dict] | None = None) -> list[RevisionDoc]:
    return [
        RevisionDoc(
            revision_id=item["revision"],
            subject_id=item["id"],
            subject_type="component",
            document={key: value for key, value in item.items() if key not in ("id", "revision")},
        )
        for item in components
    ] + [
        RevisionDoc(
            revision_id=item["revision"],
            subject_id=item["id"],
            subject_type="connection",
            document={key: value for key, value in item.items() if key not in ("id", "revision")},
        )
        for item in connections or []
    ]


def _subject(handle: str, **overrides: object) -> dict:
    subject = {"id": uuid4(), "revision": uuid4(), **_component(handle), **overrides}
    return subject


def test_identical_graph_produces_no_ops() -> None:
    vpc = _subject("orders-vpc")
    assert build_restore_ops(_graph([vpc]), _docs([vpc])) == []


def test_deleted_component_returns_under_a_temp_id() -> None:
    parent = _subject("orders-vpc")
    child = _subject("private-a", parentId=str(parent["id"]))

    ops = build_restore_ops(_graph([]), _docs([parent, child]))

    adds = [op for op in ops if op["op"] == "component.add"]
    assert len(adds) == 2
    parent_temp = next(op["component"]["tempId"] for op in adds if op["component"]["handle"] == "orders-vpc")
    child_add = next(op for op in adds if op["component"]["handle"] == "private-a")
    assert child_add["component"]["parentId"] == parent_temp


def test_changed_overrides_set_and_unset() -> None:
    vpc = _subject("orders-vpc", overrides={"cidr_block": "10.0.0.0/16", "multi_az": True})
    target = {**_subject("orders-vpc", overrides={"cidr_block": "10.1.0.0/16"}), "id": vpc["id"]}

    ops = build_restore_ops(_graph([vpc]), _docs([target]))

    assert {
        "op": "component.update",
        "targetId": str(vpc["id"]),
        "path": "/overrides/cidr_block",
        "value": "10.1.0.0/16",
    } in ops
    assert {
        "op": "component.update",
        "targetId": str(vpc["id"]),
        "path": "/overrides/multi_az",
        "unset": True,
    } in ops


def test_reparent_emits_a_reparent_op() -> None:
    vpc = _subject("orders-vpc")
    subnet = _subject("private-a", parentId=str(vpc["id"]))
    target = {**_subject("private-a", parentId=None), "id": subnet["id"], "revision": uuid4()}

    ops = build_restore_ops(_graph([vpc, subnet]), _docs([vpc, target]))

    assert {"op": "component.reparent", "targetId": str(subnet["id"]), "parentId": None} in ops


def test_handle_rename_is_an_update() -> None:
    vpc = _subject("orders-vpc")
    target = {**_subject("renamed-vpc"), "id": vpc["id"]}

    ops = build_restore_ops(_graph([vpc]), _docs([target]))

    assert {
        "op": "component.update",
        "targetId": str(vpc["id"]),
        "path": "/handle",
        "value": "renamed-vpc",
    } in ops


def test_extra_component_and_edge_are_removed() -> None:
    vpc = _subject("orders-vpc")
    extra = _subject("leftover", kind="aws_s3_bucket")
    edge = {"id": uuid4(), "revision": uuid4(), **_edge(vpc, extra)}

    ops = build_restore_ops(_graph([vpc, extra], [edge]), _docs([vpc]))

    assert {"op": "component.remove", "targetId": str(extra["id"])} in ops
    assert {"op": "edge.remove", "targetId": str(edge["id"])} in ops


def test_new_edge_to_a_new_component_uses_the_temp_id() -> None:
    vpc = _subject("orders-vpc")
    bucket = _subject("invoices", kind="aws_s3_bucket")
    edge = {"id": uuid4(), "revision": uuid4(), **_edge(vpc, bucket)}

    ops = build_restore_ops(_graph([vpc]), _docs([vpc, bucket], [edge]))

    edge_add = next(op for op in ops if op["op"] == "edge.add")["edge"]
    bucket_temp = next(
        op["component"]["tempId"]
        for op in ops
        if op["op"] == "component.add" and op["component"]["handle"] == "invoices"
    )
    assert edge_add["toId"] == bucket_temp
    assert edge_add["fromId"] == str(vpc["id"])


def test_changed_edge_is_removed_then_re_added() -> None:
    vpc = _subject("orders-vpc")
    bucket = _subject("invoices", kind="aws_s3_bucket")
    edge = {"id": uuid4(), "revision": uuid4(), **_edge(vpc, bucket)}
    target = {**edge, "revision": uuid4(), "intent": "reads_from"}

    ops = build_restore_ops(_graph([vpc, bucket], [edge]), _docs([vpc, bucket], [target]))

    assert {"op": "edge.remove", "targetId": str(edge["id"])} in ops
    assert any(op["op"] == "edge.add" and op["edge"]["intent"] == "reads_from" for op in ops)

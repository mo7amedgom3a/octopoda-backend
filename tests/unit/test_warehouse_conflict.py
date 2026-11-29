"""Field-authority conflicts: only an import colliding with a user-owned path conflicts."""

from app.modules.warehouse.domain.change_set.conflict import detect
from app.modules.warehouse.domain.change_set.pipeline import build_plan
from app.modules.warehouse.domain.value_objects import GraphSubject
from app.shared.vocabulary import Authority
from tests.unit.warehouse_factories import (
    ARCHITECTURE_ID,
    ORG_ID,
    VPC,
    component,
    live,
    ops,
    provenance_row,
    source,
)

CHANGE_SET_ID = component("probe").id


def _plan(graph, *payloads):
    return build_plan(ops(*payloads), graph, revision=2, org_id=ORG_ID, architecture_id=ARCHITECTURE_ID)


def _conflicts(plan, graph, provenance, *, authority: Authority, change_ops):
    return detect(
        plan,
        change_ops,
        provenance,
        graph,
        org_id=ORG_ID,
        architecture_id=ARCHITECTURE_ID,
        change_set_id=CHANGE_SET_ID,
        incoming_authority=authority,
        source=source("terraform-import"),
        revision=2,
    )


def _update(vpc, value: object) -> dict:
    return {
        "op": "component.update",
        "targetId": str(vpc.id),
        "path": "/overrides/multi_az",
        "value": value,
    }


def test_import_overwriting_a_user_field_conflicts() -> None:
    vpc = component("orders-vpc", type_key=VPC, overrides={"multi_az": True})
    graph = live([vpc])
    change_ops = ops(_update(vpc, False))
    plan = build_plan(change_ops, graph, revision=2, org_id=ORG_ID, architecture_id=ARCHITECTURE_ID)
    provenance = [
        provenance_row(GraphSubject.COMPONENT, vpc.id, "/overrides/multi_az", authority=Authority.USER)
    ]

    conflicts = _conflicts(plan, graph, provenance, authority=Authority.TERRAFORM, change_ops=change_ops)

    assert len(conflicts) == 1
    conflict = conflicts[0]
    assert conflict.path == "/overrides/multi_az"
    assert conflict.ours.value is True
    assert conflict.ours.authority == Authority.USER
    assert conflict.theirs.value is False
    assert conflict.theirs.authority == Authority.TERRAFORM
    assert conflict.theirs.source == "terraform-import"
    assert conflict.change_set_id == CHANGE_SET_ID
    assert conflict.expires_at is not None


def test_import_over_a_terraform_field_does_not_conflict() -> None:
    vpc = component("orders-vpc", type_key=VPC, overrides={"cidr_block": "10.0.0.0/16"})
    graph = live([vpc])
    change_ops = ops(
        {
            "op": "component.update",
            "targetId": str(vpc.id),
            "path": "/overrides/cidr_block",
            "value": "10.1.0.0/16",
        }
    )
    plan = build_plan(change_ops, graph, revision=2, org_id=ORG_ID, architecture_id=ARCHITECTURE_ID)
    provenance = [
        provenance_row(GraphSubject.COMPONENT, vpc.id, "/overrides/cidr_block", authority=Authority.TERRAFORM)
    ]

    assert _conflicts(plan, graph, provenance, authority=Authority.TERRAFORM, change_ops=change_ops) == []


def test_a_person_overwriting_a_user_field_is_not_a_conflict() -> None:
    vpc = component("orders-vpc", type_key=VPC, overrides={"multi_az": True})
    graph = live([vpc])
    change_ops = ops(_update(vpc, False))
    plan = build_plan(change_ops, graph, revision=2, org_id=ORG_ID, architecture_id=ARCHITECTURE_ID)
    provenance = [
        provenance_row(GraphSubject.COMPONENT, vpc.id, "/overrides/multi_az", authority=Authority.USER)
    ]

    assert _conflicts(plan, graph, provenance, authority=Authority.USER, change_ops=change_ops) == []


def test_untracked_paths_do_not_conflict() -> None:
    vpc = component("orders-vpc", type_key=VPC)
    graph = live([vpc])
    change_ops = ops(_update(vpc, False))
    plan = build_plan(change_ops, graph, revision=2, org_id=ORG_ID, architecture_id=ARCHITECTURE_ID)

    assert _conflicts(plan, graph, [], authority=Authority.TERRAFORM, change_ops=change_ops) == []


def test_removing_a_user_component_conflicts_on_the_root_path() -> None:
    vpc = component("orders-vpc", type_key=VPC)
    graph = live([vpc])
    change_ops = ops({"op": "component.remove", "targetId": str(vpc.id)})
    plan = build_plan(change_ops, graph, revision=2, org_id=ORG_ID, architecture_id=ARCHITECTURE_ID)
    provenance = [provenance_row(GraphSubject.COMPONENT, vpc.id, "/", authority=Authority.USER)]

    conflicts = _conflicts(plan, graph, provenance, authority=Authority.TERRAFORM, change_ops=change_ops)
    assert [conflict.path for conflict in conflicts] == ["/"]
    assert conflicts[0].theirs.value is None

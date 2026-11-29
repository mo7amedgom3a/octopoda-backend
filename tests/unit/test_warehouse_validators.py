"""Structural validators: kinds, containment, cycles, handles, edges and schema limits."""

import pytest

from app.modules.warehouse.application.validation import _schema_issues
from app.modules.warehouse.domain.catalog import KindSnapshot
from app.modules.warehouse.domain.change_set import codes
from app.modules.warehouse.domain.change_set.pipeline import build_plan
from app.modules.warehouse.domain.change_set.validators import check_op_support, validate
from app.modules.warehouse.domain.repositories import LiveGraph
from app.modules.warehouse.domain.value_objects import GraphSubject
from tests.unit.warehouse_factories import (
    ARCHITECTURE_ID,
    BUCKET,
    LAMBDA,
    ORG_ID,
    ROLE,
    SUBNET,
    VPC,
    all_kinds,
    component,
    connection,
    kind,
    live,
    ops,
)


def _issues(payload: list[dict], graph: LiveGraph | None = None, kinds=None) -> list:
    graph = graph or live()
    plan = build_plan(ops(*payload), graph, revision=2, org_id=ORG_ID, architecture_id=ARCHITECTURE_ID)
    return validate(plan, graph, kinds or all_kinds())


def _codes(issues: list) -> set[str]:
    return {issue.code for issue in issues if issue.blocking}


def _add(handle: str, type_key: str, **extra) -> dict:
    return {"op": "component.add", "component": {"handle": handle, "kind": type_key, **extra}}


# --- kinds and handles -------------------------------------------------------------------------


def test_unknown_kind_is_blocking() -> None:
    issues = _issues([_add("mystery", "aws_unknown_thing")])
    assert codes.ERROR_INVALID_KIND in _codes(issues)


def test_duplicate_handle_against_a_live_component_is_blocking() -> None:
    vpc = component("orders-vpc", type_key=VPC)
    issues = _issues([_add("orders-vpc", VPC)], live([vpc]))
    assert codes.ERROR_INVALID_OP in _codes(issues)
    assert any("already used" in issue.message for issue in issues)


def test_duplicate_handle_inside_one_change_set_is_blocking() -> None:
    issues = _issues([_add("same", VPC), _add("same", BUCKET)])
    assert codes.ERROR_INVALID_OP in _codes(issues)


def test_invalid_handle_shape_is_blocking() -> None:
    issues = _issues([_add("Orders VPC", VPC)])
    assert codes.ERROR_INVALID_OP in _codes(issues)


# --- containment -------------------------------------------------------------------------------


def test_root_kind_cannot_have_a_parent() -> None:
    vpc = component("orders-vpc", type_key=VPC)
    issues = _issues(
        [_add("invoices", BUCKET, parentId=str(vpc.id))],
        live([vpc]),
    )
    assert codes.ERROR_INVALID_PARENT in _codes(issues)


def test_allowed_parent_is_enforced() -> None:
    bucket = component("invoices", type_key=BUCKET)
    issues = _issues([_add("orders-api", LAMBDA, parentId=str(bucket.id))], live([bucket]))
    assert codes.ERROR_INVALID_PARENT in _codes(issues)


def test_missing_parent_is_blocking() -> None:
    issues = _issues([_add("orders-api", LAMBDA, parentId=str(component("x").id))])
    assert codes.ERROR_INVALID_PARENT in _codes(issues)


def test_containment_cycle_is_blocking() -> None:
    container = kind("k_container", parents=("k_container",))
    kinds = {"k_container": container}
    outer = component("outer", type_key="k_container")
    inner = component("inner", type_key="k_container", parent=outer)

    issues = _issues(
        [
            {
                "op": "component.reparent",
                "targetId": str(outer.id),
                "parentId": str(inner.id),
            }
        ],
        live([outer, inner]),
        kinds,
    )
    assert codes.ERROR_CYCLE in _codes(issues)


# --- ownership (companions) -------------------------------------------------------------------


def test_companion_owned_by_a_declared_owner_is_accepted() -> None:
    issues = _issues(
        [
            _add("orders", LAMBDA, tempId="fn", overrides={"role": "x", "function_name": "orders"}),
            _add("orders-role", ROLE, ownedById="fn"),
        ]
    )
    assert codes.ERROR_INVALID_PARENT not in _codes(issues)


def test_companion_of_an_undeclared_owner_kind_is_blocking() -> None:
    issues = _issues(
        [
            _add("invoices", BUCKET, tempId="bucket"),
            _add("orders-role", ROLE, ownedById="bucket"),
        ]
    )
    assert codes.ERROR_INVALID_PARENT in _codes(issues)
    assert any("not a companion" in issue.message for issue in issues)


def test_owner_must_be_a_live_component() -> None:
    issues = _issues([_add("orders-role", ROLE, ownedById=str(component("ghost").id))])
    assert codes.ERROR_INVALID_PARENT in _codes(issues)
    assert any("owner must be a live component" in issue.message for issue in issues)


def test_a_component_cannot_own_itself() -> None:
    issues = _issues([_add("orders-role", ROLE, tempId="me", ownedById="me")])
    assert codes.ERROR_INVALID_PARENT in _codes(issues)
    assert any("cannot own itself" in issue.message for issue in issues)


def test_removing_a_component_with_live_children_is_blocking() -> None:
    vpc = component("orders-vpc", type_key=VPC)
    subnet = component("private-a", type_key=SUBNET, parent=vpc)
    issues = _issues([{"op": "component.remove", "targetId": str(vpc.id)}], live([vpc, subnet]))
    assert codes.ERROR_INVALID_PARENT in _codes(issues)


# --- edges -------------------------------------------------------------------------------------


def test_disallowed_intent_is_blocking() -> None:
    api = component("orders-api", type_key=LAMBDA)
    bucket = component("invoices", type_key=BUCKET)
    issues = _issues(
        [
            {
                "op": "edge.add",
                "edge": {
                    "fromId": str(api.id),
                    "toId": str(bucket.id),
                    "intent": "triggers",
                },
            }
        ],
        live([api, bucket]),
    )
    assert codes.ERROR_INVALID_EDGE in _codes(issues)


def test_kinds_without_a_rule_cannot_be_connected() -> None:
    vpc = component("orders-vpc", type_key=VPC)
    bucket = component("invoices", type_key=BUCKET)
    issues = _issues(
        [
            {
                "op": "edge.add",
                "edge": {"fromId": str(vpc.id), "toId": str(bucket.id), "intent": "routes_to"},
            }
        ],
        live([vpc, bucket]),
    )
    assert codes.ERROR_INVALID_EDGE in _codes(issues)


def test_disallowed_action_is_blocking() -> None:
    api = component("orders-api", type_key=LAMBDA)
    bucket = component("invoices", type_key=BUCKET)
    issues = _issues(
        [
            {
                "op": "edge.add",
                "edge": {
                    "fromId": str(api.id),
                    "toId": str(bucket.id),
                    "intent": "writes_to",
                    "actions": ["s3:DeleteBucket"],
                },
            }
        ],
        live([api, bucket]),
    )
    assert codes.ERROR_INVALID_EDGE in _codes(issues)


def test_self_edge_is_blocking() -> None:
    api = component("orders-api", type_key=LAMBDA)
    issues = _issues(
        [
            {
                "op": "edge.add",
                "edge": {"fromId": str(api.id), "toId": str(api.id), "intent": "reads_from"},
            }
        ],
        live([api]),
    )
    assert codes.ERROR_INVALID_EDGE in _codes(issues)


def test_duplicate_edge_is_blocking() -> None:
    api = component("orders-api", type_key=LAMBDA)
    bucket = component("invoices", type_key=BUCKET)
    existing = connection(api, bucket)
    issues = _issues(
        [
            {
                "op": "edge.add",
                "edge": {"fromId": str(api.id), "toId": str(bucket.id), "intent": "writes_to"},
            }
        ],
        live([api, bucket], [existing]),
    )
    assert codes.ERROR_INVALID_EDGE in _codes(issues)


# --- unsupported ops ---------------------------------------------------------------------------


def test_layout_update_names_the_owner() -> None:
    issues = check_op_support(
        ops(
            {
                "op": "layout.update",
                "viewId": "default",
                "targetId": str(component("x").id),
                "patch": {},
            }
        )
    )
    assert [issue.code for issue in issues] == [codes.ERROR_INVALID_OP]
    assert "layout" in issues[0].message
    assert issues[0].path == "/ops/0/op"


def test_version_create_names_the_phase() -> None:
    issues = check_op_support(ops({"op": "version.create"}))
    assert "P3" in issues[0].message


def test_evidence_attach_is_rejected() -> None:
    issues = check_op_support(ops({"op": "evidence.attach", "evidenceId": str(component("x").id)}))
    assert "P5" in issues[0].message


# --- attributes --------------------------------------------------------------------------------


def test_missing_required_attribute_is_only_a_warning() -> None:
    issues = _issues([_add("orders-api", LAMBDA)])
    warnings = [issue for issue in issues if not issue.blocking]
    assert warnings, "the lambda is missing function_name and role"
    assert not _codes(issues)
    assert all(issue.severity.value == "medium" for issue in warnings)


def test_schema_type_violation_blocks() -> None:
    graph = live()
    plan = build_plan(
        ops(_add("orders-vpc", VPC, overrides={"cidr_block": 5})),
        graph,
        revision=2,
        org_id=ORG_ID,
        architecture_id=ARCHITECTURE_ID,
    )
    issues = _schema_issues(plan, all_kinds())
    assert issues
    assert all(issue.blocking for issue in issues)
    assert issues[0].path == "/ops/0/component/overrides/cidr_block"


def test_schema_unknown_property_blocks() -> None:
    plan = build_plan(
        ops(_add("orders-vpc", VPC, overrides={"cidrBlock": "10.0.0.0/16"})),
        live(),
        revision=2,
        org_id=ORG_ID,
        architecture_id=ARCHITECTURE_ID,
    )
    issues = _schema_issues(plan, all_kinds())
    assert issues and "Additional properties" in issues[0].message


def test_schema_required_is_not_reported_twice() -> None:
    """``required`` becomes a warning in the validator, never a blocking schema issue (WH16)."""
    plan = build_plan(
        ops(_add("orders-api", LAMBDA)),
        live(),
        revision=2,
        org_id=ORG_ID,
        architecture_id=ARCHITECTURE_ID,
    )
    issues = _schema_issues(plan, all_kinds())
    assert not [issue for issue in issues if "required" in issue.message]


def test_deleting_through_component_update_is_rejected() -> None:
    vpc = component("orders-vpc", type_key=VPC)
    issues = _issues(
        [
            {
                "op": "component.update",
                "targetId": str(vpc.id),
                "path": "/lifecycle",
                "value": "deleted",
            }
        ],
        live([vpc]),
    )
    assert codes.ERROR_INVALID_OP in _codes(issues)
    assert any("component.remove" in issue.message for issue in issues)


def test_pure_change_set_has_no_issues() -> None:
    vpc = component("orders-vpc", type_key=VPC)
    api = component("orders-api", type_key=LAMBDA)
    bucket = component("invoices", type_key=BUCKET)
    issues = _issues(
        [
            {
                "op": "edge.add",
                "edge": {
                    "fromId": str(api.id),
                    "toId": str(bucket.id),
                    "intent": "writes_to",
                    "actions": ["s3:PutObject"],
                },
            }
        ],
        live([vpc, api, bucket]),
    )
    blocking = [issue for issue in issues if issue.blocking]
    assert blocking == []


def test_issue_paths_point_at_the_op() -> None:
    issues = _issues([_add("bad handle", VPC)])
    assert issues[0].path == "/ops/0/component/handle"
    assert issues[0].target_id is not None


def test_kinds_snapshot_is_required_for_edge_rules() -> None:
    api = component("orders-api", type_key=LAMBDA)
    bucket = component("invoices", type_key=BUCKET)
    issues = _issues(
        [
            {
                "op": "edge.add",
                "edge": {"fromId": str(api.id), "toId": str(bucket.id), "intent": "writes_to"},
            }
        ],
        live([api, bucket]),
        {LAMBDA: kind(LAMBDA)},
    )
    assert codes.ERROR_INVALID_EDGE in _codes(issues)


@pytest.mark.parametrize("type_key", [VPC, SUBNET, LAMBDA, BUCKET])
def test_issue_subject_is_a_component(type_key: str) -> None:
    plan = build_plan(
        ops(_add("thing", type_key)),
        live(),
        revision=2,
        org_id=ORG_ID,
        architecture_id=ARCHITECTURE_ID,
    )
    assert next(iter(plan.components))
    assert plan.origin_index(GraphSubject.COMPONENT, next(iter(plan.components))) == 0


def test_unknown_kind_snapshot_skips_edge_rules_gracefully() -> None:
    api = component("orders-api", type_key=LAMBDA)
    bucket = component("invoices", type_key=BUCKET)
    kinds: dict[str, KindSnapshot] = {}
    issues = _issues(
        [
            {
                "op": "edge.add",
                "edge": {"fromId": str(api.id), "toId": str(bucket.id), "intent": "writes_to"},
            }
        ],
        live([api, bucket]),
        kinds,
    )
    assert not [issue for issue in issues if issue.blocking]

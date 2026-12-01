"""DSL printer (canonical, lossless) and compiler (minimal warehouse ops, renames keep ids)."""

from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import TypeAdapter

from app.modules.dsl.domain import diagnostics as codes
from app.modules.dsl.domain.compiler import CompileResult, compile_document, document_graph, temp_id
from app.modules.dsl.domain.graph import GraphModel
from app.modules.dsl.domain.kinds import KindIndex
from app.modules.dsl.domain.parser import parse
from app.modules.dsl.domain.printer import format_scalar, print_graph
from app.modules.dsl.domain.semantics import check
from app.modules.warehouse.domain.change_set.ops import ChangeOp
from tests.unit.dsl_factories import component, edge, graph, kind_index, orders_infra_graph

GOLDEN = Path(__file__).resolve().parents[2] / "examples" / "orders-infra" / "orders.octo"
OPS = TypeAdapter(list[ChangeOp])


@pytest.fixture(scope="module")
def index() -> KindIndex:
    return kind_index()


def ids() -> dict[str, str]:
    return {name: str(uuid4()) for name in ("vpc", "subnet", "fn", "role", "bucket", "queue", "e1")}


def base_graph(i: dict[str, str]) -> GraphModel:
    return graph(
        component(i["vpc"], "main", "aws_vpc", cidr_block="10.0.0.0/16"),
        component(i["subnet"], "private-a", "aws_subnet", parent=i["vpc"], cidr_block="10.0.2.0/24"),
        component(
            i["fn"],
            "orders",
            "aws_lambda_function",
            parent=i["subnet"],
            memory_size=1024,
            runtime="python3.12",
        ),
        component(i["role"], "orders-role", "aws_iam_role", owner=i["fn"]),
        component(i["bucket"], "invoices", "aws_s3_bucket"),
        edge(i["e1"], i["fn"], i["bucket"], "writes_to", actions=("s3:PutObject",)),
        revision=7,
    )


def compile_text(text: str, current: GraphModel, index: KindIndex, **kw: Any) -> CompileResult:
    document, syntax = parse(text)
    resolved, semantic = check(document, index)
    assert syntax + semantic == [], syntax + semantic
    return compile_document(document, resolved, current, **kw)


def edit(text: str, old: str, new: str) -> str:
    assert old in text, old
    return text.replace(old, new)


# --- printer ---------------------------------------------------------------------------------


def test_print_is_canonical() -> None:
    i = ids()
    assert print_graph(base_graph(i), architecture_name="orders") == (
        "architecture orders\n"
        "\n"
        "s3 invoices\n"
        "vpc main cidr_block=10.0.0.0/16\n"
        "  subnet private-a cidr_block=10.0.2.0/24\n"
        "    lambda orders memory_size=1024 runtime=python3.12\n"
        "iam-role orders-role of orders\n"
        "\n"
        "orders -> invoices : writes_to [s3:PutObject]\n"
    )


def test_empty_graph_prints_only_the_header() -> None:
    assert print_graph(GraphModel.empty()) == ""
    assert print_graph(GraphModel.empty(), architecture_name="a") == "architecture a\n"


@pytest.mark.parametrize(
    ("value", "printed"),
    [
        ("plain", "plain"),
        ("true", '"true"'),
        ("1024", '"1024"'),
        ("16.4", '"16.4"'),
        ("has space", '"has space"'),
        ("", '""'),
        ("a->b", '"a->b"'),
        ("ends:", '"ends:"'),
        ("#hash", '"#hash"'),
        (False, "false"),
        (None, "null"),
        (1.5, "1.5"),
    ],
)
def test_scalars_are_quoted_only_when_needed(value: Any, printed: str) -> None:
    assert format_scalar(value) == printed


def test_orders_infra_import_prints_the_golden_file() -> None:
    assert print_graph(orders_infra_graph(), architecture_name="orders-infra") == GOLDEN.read_text()


def test_round_trip_and_idempotent_format(index: KindIndex) -> None:
    text = GOLDEN.read_text()
    document, syntax = parse(text)
    resolved, semantic = check(document, index)
    assert syntax + semantic == []
    reparsed = document_graph(document, resolved)
    assert print_graph(reparsed, architecture_name="orders-infra") == text


def test_overrides_survive_a_round_trip_exactly(index: KindIndex) -> None:
    overrides = {
        "tags": {"Team": "orders", "cost-center": "42"},
        "environment": [{"variables": {"A": "1", "B": "true"}}],
        "description": "multi word -> value",
        "timeout": 30,
        "publish": False,
    }
    current = graph(component("x", "fn", "aws_lambda_function", **overrides))
    document, _ = parse(print_graph(current))
    resolved, _ = check(document, index)
    assert document_graph(document, resolved).components["fn"].overrides == overrides


def test_unrepresentable_keys_are_skipped_not_corrupted() -> None:
    current = graph(component("x", "thing", "generic", **{"ok": 1, "bad key": 2}))
    assert print_graph(current) == "generic thing ok=1\n"


# --- compiler --------------------------------------------------------------------------------


def test_printed_head_compiles_to_no_ops(index: KindIndex) -> None:
    i = ids()
    current = base_graph(i)
    result = compile_text(print_graph(current), current, index)
    assert (result.ops, result.diagnostics) == ([], [])


def test_orders_infra_golden_compiles_to_no_ops(index: KindIndex) -> None:
    current = orders_infra_graph()
    assert compile_text(GOLDEN.read_text(), current, index).ops == []


def test_one_line_edit_is_one_op(index: KindIndex) -> None:
    i = ids()
    current = base_graph(i)
    text = edit(print_graph(current), "memory_size=1024", "memory_size=2048")
    result = compile_text(text, current, index)
    assert result.ops == [
        {"op": "component.update", "targetId": i["fn"], "path": "/overrides/memory_size", "value": 2048}
    ]
    assert result.op_spans[0].line == 4
    assert result.summary.updated == ["orders"]


def test_removing_a_key_unsets_it(index: KindIndex) -> None:
    i = ids()
    current = base_graph(i)
    text = edit(print_graph(current), " runtime=python3.12", "")
    assert compile_text(text, current, index).ops == [
        {"op": "component.update", "targetId": i["fn"], "path": "/overrides/runtime", "unset": True}
    ]


def test_rename_keeps_the_id_and_is_idempotent(index: KindIndex) -> None:
    i = ids()
    current = base_graph(i)
    text = print_graph(current)
    text = edit(text, "lambda orders ", "lambda orders-api was orders ")
    text = edit(text, "of orders\n", "of orders-api\n")
    text = edit(text, "orders -> invoices", "orders-api -> invoices")
    result = compile_text(text, current, index)
    assert result.ops == [
        {"op": "component.update", "targetId": i["fn"], "path": "/handle", "value": "orders-api"}
    ]
    assert result.summary.renamed == {"orders": "orders-api"}

    # After the change set lands, the `was` clause left in the text is a no-op.
    renamed = graph(
        *(
            c if c.id != i["fn"] else component(c.id, "orders-api", c.kind, parent=c.parent_id, **c.overrides)
            for c in current.components.values()
        ),
        *current.edges.values(),
    )
    assert compile_text(text, renamed, index).ops == []


def test_rename_via_request_map(index: KindIndex) -> None:
    i = ids()
    current = base_graph(i)
    text = print_graph(current).replace("orders", "orders-api").replace("orders-api-role", "orders-role")
    result = compile_text(text, current, index, renames={"orders": "orders-api"})
    assert [op["path"] for op in result.ops] == ["/handle"]


def test_without_a_rename_a_new_handle_is_delete_plus_add(index: KindIndex) -> None:
    current = graph(component(str(uuid4()), "a", "aws_s3_bucket"))
    result = compile_text("s3 b\n", current, index)
    assert [op["op"] for op in result.ops] == ["component.add", "component.remove"]


@pytest.mark.parametrize(
    ("text", "renames", "code"),
    [
        ("s3 b was ghost\n", None, codes.COMPILE_UNKNOWN_RENAME),
        ("s3 b was a\ns3 a\n", None, codes.COMPILE_RENAME_CONFLICT),
        ("s3 b\n", {"a": "zzz"}, codes.COMPILE_UNKNOWN_RENAME),
        ("sqs a\n", None, codes.COMPILE_KIND_CHANGE),
    ],
)
def test_compile_errors(index: KindIndex, text: str, renames: dict[str, str] | None, code: str) -> None:
    current = graph(component(str(uuid4()), "a", "aws_s3_bucket"))
    result = compile_text(text, current, index, renames=renames)
    assert code in [d.code for d in result.diagnostics]
    assert result.ops == []


def test_owner_change_is_rejected(index: KindIndex) -> None:
    i = ids()
    current = base_graph(i)
    text = edit(print_graph(current), "iam-role orders-role of orders", "iam-role orders-role")
    assert [d.code for d in compile_text(text, current, index).diagnostics] == [codes.COMPILE_OWNER_CHANGE]


def test_reparent_add_with_temp_parent_and_edges(index: KindIndex) -> None:
    i = ids()
    current = base_graph(i)
    text = print_graph(current)
    text = edit(text, "    lambda orders", "  subnet private-b\n    lambda orders")
    text += "sqs jobs\norders -> jobs : publish [sqs:SendMessage]\n"
    text = edit(text, "[s3:PutObject]", "[s3:PutObject, s3:GetObject]")
    result = compile_text(text, current, index)
    by_op = [op["op"] for op in result.ops]
    assert by_op == [
        "component.add",
        "component.add",
        "component.reparent",
        "edge.add",
        "edge.update",
    ]
    subnet_add, queue_add, reparent, edge_add, edge_update = result.ops
    assert subnet_add["component"] == {
        "tempId": temp_id("private-b"),
        "handle": "private-b",
        "kind": "aws_subnet",
        "overrides": {},
        "parentId": i["vpc"],
    }
    assert reparent == {"op": "component.reparent", "targetId": i["fn"], "parentId": temp_id("private-b")}
    assert edge_add["edge"] == {
        "fromId": i["fn"],
        "toId": temp_id("jobs"),
        "intent": "publishes_to",
        "actions": ["sqs:SendMessage"],
    }
    assert edge_update == {
        "op": "edge.update",
        "targetId": i["e1"],
        "path": "/actions",
        "value": ["s3:PutObject", "s3:GetObject"],
    }
    assert queue_add["component"]["kind"] == "aws_sqs_queue"


def test_removing_a_component_drops_its_edges_implicitly(index: KindIndex) -> None:
    i = ids()
    current = base_graph(i)
    text = edit(print_graph(current), "s3 invoices\n", "")
    text = edit(text, "orders -> invoices : writes_to [s3:PutObject]\n", "")
    result = compile_text(text, current, index)
    assert result.ops == [{"op": "component.remove", "targetId": i["bucket"]}]


def test_intent_change_is_edge_remove_plus_add(index: KindIndex) -> None:
    i = ids()
    current = base_graph(i)
    text = edit(print_graph(current), "writes_to [s3:PutObject]", "reads_writes [s3:PutObject]")
    assert [op["op"] for op in compile_text(text, current, index).ops] == ["edge.add", "edge.remove"]


def test_fields_the_dsl_does_not_own_are_never_touched(index: KindIndex) -> None:
    current = graph(component(str(uuid4()), "a", "generic", **{"weird key": 1, "x": 1}))
    result = compile_text("generic a\n", current, index)
    assert [op["path"] for op in result.ops] == ["/overrides/x"]


def test_long_handles_get_a_bounded_temp_id() -> None:
    handle = "a" * 128
    assert len(temp_id(handle)) <= 64
    assert temp_id(handle) == temp_id(handle)


def test_every_emitted_op_is_a_valid_warehouse_change_op(index: KindIndex) -> None:
    """Contract: the DSL emits the warehouse vocabulary byte for byte."""
    i = ids()
    current = base_graph(i)
    text = print_graph(current)
    text = edit(text, "lambda orders ", "lambda orders-api was orders ")
    text = edit(text, "of orders\n", "of orders-api\n")
    text = edit(text, "orders -> invoices : writes_to", "orders-api -> invoices : reads_writes")
    text = edit(text, " runtime=python3.12", " timeout=60")
    text = edit(text, "    lambda", "  subnet b\n    lambda")
    text = edit(text, "s3 invoices\n", "sqs jobs\n")
    text += "orders-api -> jobs : publish\n"
    text = edit(text, "orders-api -> invoices : reads_writes [s3:PutObject]\n", "")
    result = compile_text(text, current, index)
    assert {op["op"] for op in result.ops} >= {
        "component.add",
        "component.update",
        "component.reparent",
        "component.remove",
        "edge.add",
    }
    parsed = OPS.validate_python(result.ops)
    assert len(parsed) == len(result.ops)
    update = next(op for op in parsed if op.op == "component.update")
    assert isinstance(update.target_id, UUID)

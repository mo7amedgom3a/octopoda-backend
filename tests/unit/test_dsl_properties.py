"""Property tests for the DSL (A-DSL-09).

* the lexer/parser never raise, whatever the input;
* ``parse(print(g)) == g`` modulo ids, and printing is idempotent;
* ``compile(print(g), g)`` emits nothing;
* ``apply(g1, compile(print(g2), g1)) == g2`` modulo ids — the compiler's ops really move the
  graph to what the text says (checked with a small in-memory applier of the warehouse ops).
"""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.modules.dsl.domain.compiler import compile_document, document_graph
from app.modules.dsl.domain.diagnostics import has_errors
from app.modules.dsl.domain.graph import GraphComponent, GraphEdge, GraphModel
from app.modules.dsl.domain.kinds import KindIndex
from app.modules.dsl.domain.parser import parse
from app.modules.dsl.domain.printer import print_graph
from app.modules.dsl.domain.semantics import check
from tests.unit.dsl_factories import kind_index

INDEX: KindIndex = kind_index()
PROPERTY_SETTINGS = settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])

# Values that stress quoting: spaces, quotes, '#', '->', ':' endings, number/bool look-alikes,
# unicode line separators.
TRICKY_TEXT = st.one_of(
    st.sampled_from(["true", "null", "42", "1.5", "a b", 'q"uote', "#x", "a->b", "end:", "", chr(0x2028)]),
    st.text(min_size=0, max_size=12),
)
SCALAR: dict[str, st.SearchStrategy[Any]] = {
    "string": TRICKY_TEXT,
    "integer": st.integers(min_value=-(10**6), max_value=10**6),
    "boolean": st.booleans(),
    "number": st.one_of(
        st.integers(-1000, 1000), st.floats(-1e6, 1e6, allow_nan=False, allow_infinity=False)
    ),
}
TAG_KEYS = st.one_of(
    st.from_regex(r"[A-Za-z][A-Za-z0-9_-]{0,8}", fullmatch=True), st.sampled_from(["has space", "a.b"])
)


def _overrides(type_key: str) -> st.SearchStrategy[dict[str, Any]]:
    kind = INDEX.get(type_key)
    assert kind is not None
    scalar_keys = sorted(k for k, p in kind.properties.items() if p.get("type") in SCALAR)
    entries: list[st.SearchStrategy[tuple[str, Any]]] = (
        [
            st.sampled_from(scalar_keys).flatmap(
                lambda key: SCALAR[str(kind.properties[key]["type"])].map(lambda value: (key, value))
            )
        ]
        if scalar_keys
        else []
    )
    if "tags" in kind.properties:
        entries.append(st.dictionaries(TAG_KEYS, TRICKY_TEXT, max_size=3).map(lambda tags: ("tags", tags)))
    if not entries:
        return st.just({})
    return st.lists(st.one_of(*entries), max_size=4).map(dict)


@st.composite
def graphs(draw: st.DrawFn) -> GraphModel:
    """A catalog-valid graph; same handle ⇒ same kind and owner (so two graphs can be diffed)."""
    comps: list[GraphComponent] = []

    def add(handle: str, type_key: str, parent: str | None = None, owner: str | None = None) -> str:
        comps.append(GraphComponent(handle, handle, type_key, parent, owner, draw(_overrides(type_key))))
        return handle

    vpcs = [add(f"vpc-{i}", "aws_vpc") for i in range(2) if draw(st.booleans())]
    subnets = [
        add(f"subnet-{i}", "aws_subnet", draw(st.sampled_from(vpcs)))
        for i in range(3)
        if vpcs and draw(st.booleans())
    ]
    lambdas = [
        add(
            f"fn-{i}",
            "aws_lambda_function",
            draw(st.one_of(st.none(), st.sampled_from(subnets))) if subnets else None,
        )
        for i in range(3)
        if draw(st.booleans())
    ]
    for fn in lambdas:
        if draw(st.booleans()):
            add(f"{fn}-role", "aws_iam_role", owner=fn)
    buckets = [add(f"s3-{i}", "aws_s3_bucket") for i in range(2) if draw(st.booleans())]
    queues = [add(f"sqs-{i}", "aws_sqs_queue") for i in range(2) if draw(st.booleans())]
    for i in range(2):
        if vpcs and draw(st.booleans()):
            add(f"sg-{i}", "aws_security_group", draw(st.one_of(st.none(), st.sampled_from(vpcs))))
    if draw(st.booleans()):
        comps.append(
            GraphComponent("thing", "thing", "generic", None, None, {"free form": 1, "x": [1, {"y": None}]})
        )

    edges: dict[tuple[str, str, str], GraphEdge] = {}
    for fn in lambdas:
        for target in buckets + queues:
            if not draw(st.booleans()):
                continue
            target_kind = "aws_s3_bucket" if target.startswith("s3") else "aws_sqs_queue"
            rule = INDEX.rule("aws_lambda_function", target_kind)
            assert rule is not None
            intent = draw(st.sampled_from(sorted(rule.intents)))
            actions = (
                tuple(draw(st.lists(st.sampled_from(sorted(rule.actions)), unique=True, max_size=2)))
                if rule.actions
                else ()
            )
            protocol = draw(st.one_of(st.none(), st.sampled_from(["https", "tcp"])))
            port = draw(st.one_of(st.none(), st.integers(1, 65535)))
            edges[(fn, target, intent)] = GraphEdge(
                f"{fn}>{target}:{intent}", fn, target, intent, protocol, port, actions
            )
    for queue in queues:
        for fn in lambdas:
            if draw(st.booleans()):
                edges[(queue, fn, "triggers")] = GraphEdge(f"{queue}>{fn}", queue, fn, "triggers")
    return GraphModel(comps, edges.values(), revision=1)


def normalized(g: GraphModel) -> tuple[dict[str, Any], set[tuple[Any, ...]]]:
    def canon(value: Any) -> str:
        return json.dumps(value, sort_keys=True)

    components = {
        c.handle: (
            c.kind,
            g.handle_of(c.parent_id) if c.parent_id else None,
            g.handle_of(c.owned_by_id) if c.owned_by_id else None,
            canon({k: v for k, v in c.overrides.items() if " " not in k and "." not in k}),
        )
        for c in g.components.values()
    }
    edges = {
        (
            g.handle_of(e.from_id),
            g.handle_of(e.to_id),
            e.intent,
            e.actions,
            e.protocol,
            e.port,
            canon(e.config),
        )
        for e in g.edges.values()
    }
    return components, edges


def reparse(text: str) -> GraphModel:
    document, syntax = parse(text)
    resolved, semantic = check(document, INDEX)
    assert not has_errors(syntax + semantic), (text, syntax + semantic)
    return document_graph(document, resolved)


def with_uuids(g: GraphModel) -> GraphModel:
    """Same graph with UUID ids (the compiler emits whatever ids the graph has)."""
    mapping = {cid: str(uuid4()) for cid in g.components}
    return GraphModel(
        [
            GraphComponent(
                mapping[c.id],
                c.handle,
                c.kind,
                mapping.get(c.parent_id) if c.parent_id else None,
                mapping.get(c.owned_by_id) if c.owned_by_id else None,
                dict(c.overrides),
            )
            for c in g.components.values()
        ],
        [
            GraphEdge(
                str(uuid4()),
                mapping[e.from_id],
                mapping[e.to_id],
                e.intent,
                e.protocol,
                e.port,
                e.actions,
                dict(e.config),
            )
            for e in g.edges.values()
        ],
        revision=g.revision,
    )


def apply(g: GraphModel, ops: list[dict[str, Any]]) -> GraphModel:  # noqa: PLR0912 - one branch per op
    """A minimal applier of the warehouse ops, in the pipeline's fixed order."""
    comps = {c.id: c for c in g.components.values()}
    edges = {e.id: e for e in g.edges.values()}
    temp: dict[str, str] = {}

    def ref(value: str | None) -> str | None:
        return temp.get(value, value) if value is not None else None

    order = [
        "component.add",
        "component.update",
        "component.reparent",
        "edge.add",
        "edge.update",
        "edge.remove",
        "component.remove",
    ]
    for name in order:
        for op in (o for o in ops if o["op"] == name):
            if name == "component.add":
                temp[op["component"]["tempId"]] = str(uuid4())
        for op in (o for o in ops if o["op"] == name):
            if name == "component.add":
                d = op["component"]
                new = temp[d["tempId"]]
                comps[new] = GraphComponent(
                    new,
                    d["handle"],
                    d["kind"],
                    ref(d.get("parentId")),
                    ref(d.get("ownedById")),
                    dict(d["overrides"]),
                )
            elif name == "component.update":
                c = comps[op["targetId"]]
                if op["path"] == "/handle":
                    comps[c.id] = GraphComponent(
                        c.id, op["value"], c.kind, c.parent_id, c.owned_by_id, c.overrides
                    )
                else:
                    key = op["path"].removeprefix("/overrides/").replace("~1", "/").replace("~0", "~")
                    overrides = dict(c.overrides)
                    if op.get("unset"):
                        overrides.pop(key, None)
                    else:
                        overrides[key] = op["value"]
                    comps[c.id] = GraphComponent(
                        c.id, c.handle, c.kind, c.parent_id, c.owned_by_id, overrides
                    )
            elif name == "component.reparent":
                c = comps[op["targetId"]]
                comps[c.id] = GraphComponent(
                    c.id, c.handle, c.kind, ref(op["parentId"]), c.owned_by_id, c.overrides
                )
            elif name == "edge.add":
                d = op["edge"]
                eid = str(uuid4())
                edges[eid] = GraphEdge(
                    eid,
                    ref(d["fromId"]) or "",
                    ref(d["toId"]) or "",
                    d["intent"],
                    d.get("protocol"),
                    d.get("port"),
                    tuple(d.get("actions", ())),
                    dict(d.get("config", {})),
                )
            elif name == "edge.update":
                e = edges[op["targetId"]]
                fields = {"actions": e.actions, "protocol": e.protocol, "port": e.port, "config": e.config}
                fields[op["path"].lstrip("/")] = (
                    tuple(op["value"]) if op["path"] == "/actions" else op["value"]
                )
                edges[e.id] = GraphEdge(
                    e.id,
                    e.from_id,
                    e.to_id,
                    e.intent,
                    fields["protocol"],
                    fields["port"],
                    fields["actions"],
                    fields["config"],
                )
            elif name == "edge.remove":
                del edges[op["targetId"]]
            elif name == "component.remove":
                comps.pop(op["targetId"])
                edges = {k: e for k, e in edges.items() if op["targetId"] not in (e.from_id, e.to_id)}
    return GraphModel(comps.values(), edges.values())


# --- properties ------------------------------------------------------------------------------


@PROPERTY_SETTINGS
@given(st.text(max_size=200))
def test_parser_never_raises_on_arbitrary_text(text: str) -> None:
    document, diagnostics = parse(text)
    check(document, INDEX)
    assert isinstance(diagnostics, list)


@PROPERTY_SETTINGS
@given(
    st.lists(
        st.sampled_from(
            [
                "vpc a",
                "  subnet b",
                "    lambda c x=1",
                "a -> c : write",
                "\t",
                "=",
                "[",
                '"',
                "s3 d k={",
                "# c",
                "architecture z",
            ]
        ),
        max_size=12,
    )
)
def test_parser_never_raises_on_near_miss_documents(lines: list[str]) -> None:
    parse("\n".join(lines))


@PROPERTY_SETTINGS
@given(graphs())
def test_print_parse_round_trip_and_idempotence(g: GraphModel) -> None:
    text = print_graph(g, architecture_name="arch")
    again = reparse(text)
    assert normalized(again) == normalized(g)
    assert print_graph(again, architecture_name="arch") == text


@PROPERTY_SETTINGS
@given(graphs())
def test_compiling_the_printed_head_is_a_no_op(g: GraphModel) -> None:
    current = with_uuids(g)
    document, _ = parse(print_graph(current))
    resolved, _ = check(document, INDEX)
    result = compile_document(document, resolved, current)
    assert (result.ops, result.diagnostics) == ([], [])


@PROPERTY_SETTINGS
@given(graphs(), graphs())
def test_applying_the_compiled_ops_reaches_the_text(before: GraphModel, after: GraphModel) -> None:
    current = with_uuids(before)
    document, syntax = parse(print_graph(after))
    resolved, semantic = check(document, INDEX)
    assert not has_errors(syntax + semantic)  # enum misses are warnings
    result = compile_document(document, resolved, current)
    assert result.diagnostics == []
    assert normalized(apply(current, result.ops)) == normalized(after)

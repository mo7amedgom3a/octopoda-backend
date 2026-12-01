"""DSL lexer + parser: tokens with positions, containment from indentation, stable diagnostics."""

import pytest

from app.modules.dsl.domain import diagnostics as codes
from app.modules.dsl.domain.kinds import KIND_ALIASES, resolve_intent
from app.modules.dsl.domain.lexer import TokenType, tokenize
from app.modules.dsl.domain.parser import parse, type_word
from app.shared.vocabulary import Intent
from tests.unit.dsl_factories import catalog_kinds

SPEC_EXAMPLE = """\
# orders.octo
architecture orders-api

vpc main  cidr_block=10.0.0.0/16
  subnet public-a  cidr_block=10.0.1.0/24 availability_zone=me-central-1a
    lb web  load_balancer_type=application
  subnet private-a  cidr_block=10.0.2.0/24
    lambda orders  runtime=python3.12 memory_size=1024
    db-subnet-group orders-db-subnets of orders-db
      rds orders-db  engine=postgres instance_class=db.t4g.medium multi_az

s3  invoices
sqs orders-dlq

orders -> invoices   : writes_to [s3:PutObject, s3:GetObject]
orders -> orders-db  : reads_writes postgres:5432
orders->orders-dlq: publish
"""


def codes_of(text: str) -> list[str]:
    return [d.code for d in parse(text)[1]]


# --- kinds -----------------------------------------------------------------------------------


def test_alias_table_covers_every_catalog_kind_without_duplicates() -> None:
    catalog = {kind.type_key for kind in catalog_kinds()}
    assert set(KIND_ALIASES) == catalog
    assert len(set(KIND_ALIASES.values())) == len(KIND_ALIASES)


@pytest.mark.parametrize(
    ("token", "intent"),
    [
        ("writes_to", Intent.WRITES_TO),
        ("writes-to", Intent.WRITES_TO),
        ("write", Intent.WRITES_TO),
        ("read-write", Intent.READS_WRITES),
        ("PUBLISH", Intent.PUBLISHES_TO),
    ],
)
def test_intent_aliases(token: str, intent: Intent) -> None:
    assert resolve_intent(token) is intent


def test_unknown_intent_is_none() -> None:
    assert resolve_intent("teleports_to") is None


# --- lexer -----------------------------------------------------------------------------------


def test_tokens_carry_one_based_positions() -> None:
    lines, diagnostics = tokenize("  lambda orders memory_size=1024\n")
    assert diagnostics == []
    (line,) = lines
    assert line.indent == 2
    kind, handle, key, equals, value = line.tokens
    assert (kind.text, kind.span.line, kind.span.col, kind.span.end_col) == ("lambda", 1, 3, 9)
    assert (key.type, equals.type, value.text) == (TokenType.WORD, TokenType.EQUALS, "1024")
    assert handle.span.col == 10


def test_comments_and_blank_lines_are_skipped() -> None:
    lines, _ = tokenize("# header\n\n   # indented comment\ns3 a # trailing\n")
    assert [[t.text for t in line.tokens] for line in lines] == [["s3", "a"]]


def test_arrow_and_colon_split_without_spaces_but_not_inside_words() -> None:
    lines, _ = tokenize("a->b: writes_to [s3:PutObject] postgres:5432\n")
    types = [t.type for t in lines[0].tokens]
    assert types[:5] == [
        TokenType.WORD,
        TokenType.ARROW,
        TokenType.WORD,
        TokenType.COLON,
        TokenType.WORD,
    ]
    assert [t.text for t in lines[0].tokens if t.type is TokenType.WORD][-2:] == [
        "s3:PutObject",
        "postgres:5432",
    ]


def test_json_literal_after_equals_and_quoted_strings() -> None:
    lines, diagnostics = tokenize('s3 a tags={"a b": [1, "x]"]} name="hello world"\n')
    assert diagnostics == []
    json_token = next(t for t in lines[0].tokens if t.type is TokenType.JSON)
    string_token = next(t for t in lines[0].tokens if t.type is TokenType.STRING)
    assert json_token.value == {"a b": [1, "x]"]}
    assert string_token.value == "hello world"


def test_tab_indentation_is_diagnosed() -> None:
    _, diagnostics = tokenize("vpc a\n\tsubnet b\n")
    assert [d.code for d in diagnostics] == [codes.LEX_TAB]


def test_unterminated_string_and_bad_json() -> None:
    assert codes.LEX_UNTERMINATED_STRING in [d.code for d in tokenize('s3 a name="oops\n')[1]]
    assert codes.LEX_BAD_JSON in [d.code for d in tokenize("s3 a tags=[1,\n")[1]]


# --- parser ----------------------------------------------------------------------------------


def test_spec_example_parses_into_a_containment_tree() -> None:
    document, diagnostics = parse(SPEC_EXAMPLE)
    assert diagnostics == []
    assert document.header is not None and document.header.name == "orders-api"
    tree = [(n.kind, n.handle, n.parent) for n in document.walk()]
    assert tree == [
        ("vpc", "main", None),
        ("subnet", "public-a", "main"),
        ("lb", "web", "public-a"),
        ("subnet", "private-a", "main"),
        ("lambda", "orders", "private-a"),
        ("db-subnet-group", "orders-db-subnets", "private-a"),
        ("rds", "orders-db", "orders-db-subnets"),
        ("s3", "invoices", None),
        ("sqs", "orders-dlq", None),
    ]
    rds = next(n for n in document.walk() if n.handle == "orders-db")
    assert {a.key: a.value for a in rds.attrs} == {
        "engine": "postgres",
        "instance_class": "db.t4g.medium",
        "multi_az": True,
    }
    subnets = next(n for n in document.walk() if n.handle == "orders-db-subnets")
    assert subnets.owner == "orders-db"
    first, second, third = document.edges
    assert first.actions == ("s3:PutObject", "s3:GetObject")
    assert (second.protocol, second.port) == ("postgres", 5432)
    assert (third.source, third.target, third.intent) == ("orders", "orders-dlq", "publish")


def test_values_are_typed() -> None:
    assert type_word("true") is True
    assert type_word("1024") == 1024
    assert type_word("1.5") == 1.5
    assert type_word("1e+20") == 1e20
    assert type_word("null") is None
    assert type_word("16.4.1") == "16.4.1"
    assert type_word("007") == "007"


def test_dotted_keys_nest_and_quoted_values_stay_strings() -> None:
    document, diagnostics = parse('lambda f environment.variables.A="1" timeout="30"\n')
    assert diagnostics == []
    (node,) = document.roots
    assert [(a.path, a.value) for a in node.attrs] == [
        (("environment", "variables", "A"), "1"),
        (("timeout",), "30"),
    ]


def test_rename_clause() -> None:
    document, diagnostics = parse("lambda orders-api was orders memory_size=1\n")
    assert diagnostics == []
    (node,) = document.roots
    assert (node.handle, node.was) == ("orders-api", "orders")
    assert [a.key for a in node.attrs] == ["memory_size"]


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("vpc Main\n", codes.PARSE_BAD_HANDLE),
        ("vpc\n", codes.PARSE_EXPECTED_HANDLE),
        ("vpc a\n    subnet b\n  subnet c\n", codes.PARSE_INDENT),
        ("  vpc a\n", codes.PARSE_INDENT),
        ("a -> : x\n", codes.PARSE_BAD_EDGE),
        ("vpc a\n  a -> b : c\n", codes.PARSE_EDGE_INDENT),
        ("a -> b : c [x\n", codes.PARSE_BAD_EDGE),
        ("a -> b : c ftp:99999\n", codes.PARSE_BAD_EDGE),
        ("s3 a k= v\n", codes.PARSE_EXPECTED_VALUE),
        ("s3 a k=\n", codes.PARSE_EXPECTED_VALUE),
        ("s3 a x=1 x=2\n", codes.PARSE_DUPLICATE_KEY),
        ("s3 a x=1 x.y=2\n", codes.PARSE_DUPLICATE_KEY),
        ("s3 a bad!key=1\n", codes.PARSE_BAD_KEY),
        ("s3 a\narchitecture late\n", codes.PARSE_HEADER),
        ("architecture\n", codes.PARSE_HEADER),
        ("= a\n", codes.PARSE_UNEXPECTED_TOKEN),
        ("s3 a [x]\n", codes.PARSE_UNEXPECTED_TOKEN),
        ("lambda a was Bad\n", codes.PARSE_BAD_HANDLE),
        ("lambda a was b was c\n", codes.PARSE_UNEXPECTED_TOKEN),
        ("s3 a {\n", codes.LEX_UNEXPECTED_CHAR),
    ],
)
def test_malformed_input_never_raises_and_reports_a_stable_code(text: str, code: str) -> None:
    assert code in codes_of(text)


def test_recovery_keeps_valid_lines_and_reattaches_children() -> None:
    document, diagnostics = parse("vpc Bad\n  subnet ok\ns3 fine\n")
    assert [d.code for d in diagnostics] == [codes.PARSE_BAD_HANDLE]
    assert [(n.handle, n.parent) for n in document.walk()] == [("ok", None), ("fine", None)]


def test_bad_handle_suggests_a_fix() -> None:
    (diagnostic,) = parse("lambda My_Func\n")[1]
    assert diagnostic.fix == {"replace": "my-func"}

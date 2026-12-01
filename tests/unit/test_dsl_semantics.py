"""DSL semantic checks against the real catalog: each error points at the exact token."""

import pytest

from app.modules.dsl.domain import diagnostics as codes
from app.modules.dsl.domain.diagnostics import Diagnostic
from app.modules.dsl.domain.kinds import KindIndex
from app.modules.dsl.domain.parser import parse
from app.modules.dsl.domain.semantics import check
from tests.unit.dsl_factories import kind_index


@pytest.fixture(scope="module")
def index() -> KindIndex:
    return kind_index()


def diagnose(text: str, index: KindIndex, **kw: str) -> list[Diagnostic]:
    document, syntax = parse(text)
    assert syntax == [], syntax
    return check(document, index, **kw)[1]


def only(diagnostics: list[Diagnostic]) -> Diagnostic:
    assert len(diagnostics) == 1, diagnostics
    return diagnostics[0]


VALID = """\
vpc main cidr_block=10.0.0.0/16
  subnet private-a cidr_block=10.0.2.0/24
    lambda orders runtime=python3.12 memory_size=1024
s3 invoices
sqs jobs
orders -> invoices : write [s3:PutObject]
jobs -> orders : triggers
"""


def test_a_valid_document_has_no_diagnostics(index: KindIndex) -> None:
    document, _ = parse(VALID)
    resolved, diagnostics = check(document, index)
    assert diagnostics == []
    assert resolved.kinds["orders"] == "aws_lambda_function"
    assert resolved.intents == {0: "writes_to", 1: "triggers"}


def test_full_type_keys_and_extra_aliases_resolve(index: KindIndex) -> None:
    assert diagnose("aws_s3_bucket a\nbucket b\nalb c\n", index)[:1] in ([], [])
    document, _ = parse("aws_s3_bucket a\nbucket b\n")
    assert check(document, index)[0].kinds == {"a": "aws_s3_bucket", "b": "aws_s3_bucket"}


def test_unknown_kind_points_at_the_kind_with_a_suggestion(index: KindIndex) -> None:
    diagnostic = only(diagnose("lamda f\n", index))
    assert diagnostic.code == codes.SEM_UNKNOWN_KIND
    assert (diagnostic.span.line, diagnostic.span.col, diagnostic.span.end_col) == (1, 1, 6)
    assert diagnostic.fix == {"didYouMean": ["lambda"]}


def test_unknown_key_points_at_the_key(index: KindIndex) -> None:
    diagnostic = only(diagnose("s3 a versionning=true\n", index))
    assert diagnostic.code == codes.SEM_UNKNOWN_KEY
    assert diagnostic.span.col == 6


def test_type_mismatch_points_at_the_value(index: KindIndex) -> None:
    diagnostic = only(diagnose("sqs q visibility_timeout_seconds=soon\n", index))
    assert diagnostic.code == codes.SEM_TYPE
    assert diagnostic.span.col == len("sqs q visibility_timeout_seconds=") + 1


def test_bool_is_not_a_number(index: KindIndex) -> None:
    assert only(diagnose("sqs q delay_seconds\n", index)).code == codes.SEM_TYPE


def test_enum_miss_is_a_warning(index: KindIndex) -> None:
    diagnostic = only(diagnose("lambda f runtime=cobol\n", index))
    assert (diagnostic.code, diagnostic.severity) == (codes.SEM_TYPE, "warning")


def test_free_form_generic_accepts_any_key(index: KindIndex) -> None:
    assert diagnose("generic thing anything=1 nested.deep=x\n", index) == []


def test_lambda_inside_an_s3_bucket_is_an_invalid_parent(index: KindIndex) -> None:
    diagnostic = only(diagnose("s3 bucket\n  lambda f\n", index))
    assert diagnostic.code == codes.SEM_INVALID_PARENT
    assert diagnostic.span.line == 2


def test_root_kind_cannot_be_nested(index: KindIndex) -> None:
    diagnostic = only(diagnose("vpc v\n  s3 b\n", index))
    assert diagnostic.code == codes.SEM_INVALID_PARENT
    assert "top-level" in diagnostic.message


def test_duplicate_handle(index: KindIndex) -> None:
    diagnostic = only(diagnose("s3 a\nsqs a\n", index))
    assert (diagnostic.code, diagnostic.span.line) == (codes.SEM_DUPLICATE_HANDLE, 2)


@pytest.mark.parametrize(
    ("edge", "code"),
    [
        ("orders -> nope : writes_to", codes.SEM_UNKNOWN_HANDLE),
        ("orders -> invoices : teleports", codes.SEM_INVALID_INTENT),
        ("orders -> invoices : publishes_to", codes.SEM_INVALID_INTENT),
        ("orders -> invoices : writes_to [sqs:SendMessage]", codes.SEM_INVALID_ACTION),
        ("invoices -> orders : triggers", codes.SEM_INVALID_EDGE),
        ("orders -> orders : writes_to", codes.SEM_INVALID_EDGE),
    ],
)
def test_edge_rules_mirror_the_warehouse(index: KindIndex, edge: str, code: str) -> None:
    text = "vpc v\n  subnet s\n    lambda orders\ns3 invoices\n" + edge + "\n"
    diagnostic = only(diagnose(text, index))
    assert (diagnostic.code, diagnostic.span.line) == (code, 5)


def test_duplicate_edge(index: KindIndex) -> None:
    text = "vpc v\n  subnet s\n    lambda f\ns3 b\nf -> b : write\nf -> b : writes_to\n"
    assert only(diagnose(text, index)).code == codes.SEM_DUPLICATE_EDGE


def test_owner_must_exist_and_declare_the_companion(index: KindIndex) -> None:
    base = "vpc v\n  subnet s\n    lambda f\n"
    assert only(diagnose(base + "iam-role r of ghost\n", index)).code == codes.SEM_UNKNOWN_OWNER
    assert only(diagnose(base + "s3 b of f\n", index)).code == codes.SEM_INVALID_OWNER
    assert diagnose(base + "iam-role r of f\n", index) == []


def test_header_mismatch_is_a_warning(index: KindIndex) -> None:
    diagnostic = only(diagnose("architecture other\ns3 a\n", index, architecture_name="orders"))
    assert (diagnostic.code, diagnostic.severity) == (codes.SEM_HEADER_MISMATCH, "warning")

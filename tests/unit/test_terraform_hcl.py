"""HCL writer: escaping, alignment and fmt-stable output."""

from app.modules.terraform.application import hcl
from app.modules.terraform.application.hcl import Body, Raw


def test_literals() -> None:
    assert hcl.literal("a") == '"a"'
    assert hcl.literal(True) == "true"
    assert hcl.literal(30) == "30"
    assert hcl.literal(1.5) == "1.5"
    assert hcl.literal(["a", "b"]) == '["a", "b"]'
    assert hcl.literal({"b": "2", "a": "1"}) == '{\n  a = "1"\n  b = "2"\n}'
    assert hcl.literal(Raw("aws_vpc.main.id")) == "aws_vpc.main.id"


def test_strings_are_escaped() -> None:
    assert hcl.literal('say "hi"') == '"say \\"hi\\""'
    assert hcl.literal("line\nbreak") == '"line\\nbreak"'
    assert hcl.literal("${var.x}") == '"$${var.x}"'
    assert hcl.literal("100%{") == '"100%%{"'


def test_body_aligns_attributes_like_fmt() -> None:
    body = Body().attribute("function_name", "orders").attribute("memory_size", 1024)
    assert body.render() == ['function_name = "orders"', "memory_size   = 1024"]


def test_a_blank_line_starts_a_new_alignment_group() -> None:
    body = Body().attribute("a", 1).blank().attribute("long_name", 2)
    assert body.render() == ["a = 1", "", "long_name = 2"]


def test_blocks_are_indented_and_nested() -> None:
    body = (
        Body()
        .attribute("name", "orders")
        .block("vpc_config", Body().attribute("subnet_ids", [Raw("aws_subnet.private_a.id")]))
    )
    assert body.render() == [
        'name = "orders"',
        "vpc_config {",
        "  subnet_ids = [aws_subnet.private_a.id]",
        "}",
    ]


def test_resource_labels_are_escaped() -> None:
    lines = hcl.block("aws_s3_bucket", Body().attribute("bucket", "x"), labels=["invoices"])
    assert lines[0] == 'aws_s3_bucket "invoices" {'


def test_document_collapses_blank_lines_and_ends_with_one_newline() -> None:
    text = hcl.document(["a = 1", "", "", "b = 2", ""])
    assert text == "a = 1\n\nb = 2\n"

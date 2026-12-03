"""DslService over in-memory ports: compile maps warehouse issues to lines; limits; printing."""

from collections.abc import Sequence
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.modules.dsl.application.errors import DslTooLargeError
from app.modules.dsl.application.policy import MAX_DEPTH, MAX_TEXT_BYTES
from app.modules.dsl.application.services import DslService
from app.modules.dsl.domain import diagnostics as codes
from app.modules.dsl.domain.graph import GraphModel
from app.modules.dsl.domain.kinds import DslKind
from tests.unit.dsl_factories import catalog_kinds, component, graph

ORG, ARCH, VERSION = uuid4(), uuid4(), uuid4()


class FakeCatalog:
    def __init__(self) -> None:
        self.calls = 0

    async def kinds(self) -> list[DslKind]:
        self.calls += 1
        return list(catalog_kinds())


class FakeGraphs:
    def __init__(self, head: GraphModel | None, versions: dict[UUID, GraphModel] | None = None) -> None:
        self._head = head
        self._versions = versions or {}

    async def head(self, org_id: UUID, architecture_id: UUID) -> GraphModel | None:
        return self._head

    async def version(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> GraphModel | None:
        return self._versions.get(version_id)


class FakeValidator:
    def __init__(self, issues: list[dict[str, Any]] | None = None) -> None:
        self.issues = issues or []
        self.seen: list[Sequence[dict[str, Any]]] = []

    async def validate(
        self, org_id: UUID, architecture_id: UUID, ops: Sequence[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        self.seen.append(ops)
        return self.issues


def head_graph() -> GraphModel:
    return graph(component(str(uuid4()), "invoices", "aws_s3_bucket"), revision=3)


def service(
    head: GraphModel | None = None,
    issues: list[dict[str, Any]] | None = None,
    versions: dict[UUID, GraphModel] | None = None,
) -> tuple[DslService, FakeValidator, FakeCatalog]:
    validator, catalog = FakeValidator(issues), FakeCatalog()
    return DslService(catalog, FakeGraphs(head, versions), validator), validator, catalog


async def test_compile_returns_ops_and_the_base_revision() -> None:
    svc, validator, _ = service(head_graph())
    result = await svc.compile(ORG, ARCH, "s3 invoices\nsqs jobs\n", architecture_name="orders")
    assert result.ok
    assert result.base_revision == 3
    assert [op["op"] for op in result.ops] == ["component.add"]
    assert result.summary.added == ("jobs",)
    assert len(validator.seen) == 1


async def test_compile_on_an_empty_architecture() -> None:
    svc, _, _ = service(None)
    result = await svc.compile(ORG, ARCH, "s3 a\n")
    assert (result.ok, result.base_revision, len(result.ops)) == (True, 0, 1)


async def test_no_change_skips_the_warehouse_dry_run() -> None:
    svc, validator, _ = service(head_graph())
    result = await svc.compile(ORG, ARCH, "s3 invoices\n")
    assert (result.ok, result.ops, validator.seen) == (True, (), [])


async def test_syntax_errors_return_no_ops_and_skip_the_warehouse() -> None:
    svc, validator, _ = service(head_graph())
    result = await svc.compile(ORG, ARCH, "s3 Invoices\n")
    assert not result.ok
    assert result.ops == ()
    assert [d.code for d in result.diagnostics] == [codes.PARSE_BAD_HANDLE]
    assert validator.seen == []


async def test_warehouse_issues_are_mapped_back_to_the_line() -> None:
    issue = {
        "code": "OCTO_WH_400_INVALID_OP",
        "message": "required attribute missing",
        "blocking": True,
        "path": "/ops/0/component/overrides",
    }
    svc, _, _ = service(head_graph(), issues=[issue])
    result = await svc.compile(ORG, ARCH, "s3 invoices\n\nsqs jobs\n")
    assert not result.ok
    (diagnostic,) = result.diagnostics
    assert diagnostic.code == codes.COMPILE_WAREHOUSE
    assert diagnostic.line == 3
    assert diagnostic.data == {"warehouseCode": "OCTO_WH_400_INVALID_OP", "path": issue["path"]}
    assert result.ops == ()


async def test_non_blocking_warehouse_issues_are_warnings() -> None:
    warning = {"code": "OCTO_WH_400_INVALID_OP", "message": "advice", "blocking": False, "path": "/x"}
    svc, _, _ = service(head_graph(), issues=[warning])
    result = await svc.compile(ORG, ARCH, "s3 invoices\nsqs jobs\n")
    assert result.ok
    assert [(d.severity, d.line) for d in result.diagnostics] == [("warning", 1)]


async def test_text_over_the_byte_limit_is_413() -> None:
    svc, _, _ = service(head_graph())
    with pytest.raises(DslTooLargeError) as caught:
        await svc.parse("#" * (MAX_TEXT_BYTES + 1))
    assert caught.value.status_code == 413


async def test_nesting_over_the_depth_limit_is_413() -> None:
    text = "".join(f"{'  ' * depth}generic g{depth}\n" for depth in range(MAX_DEPTH + 1))
    svc, _, _ = service(head_graph())
    with pytest.raises(DslTooLargeError):
        await svc.parse(text)


async def test_parse_outline() -> None:
    svc, _, _ = service()
    result = await svc.parse("vpc v\n  subnet s\nmystery m\n")
    assert not result.ok
    assert [(c.handle, c.type_key, c.parent) for c in result.components] == [
        ("v", "aws_vpc", None),
        ("s", "aws_subnet", "v"),
        ("m", None, None),
    ]


async def test_format_is_canonical_and_leaves_invalid_text_alone() -> None:
    svc, _, _ = service()
    formatted = await svc.format("architecture a\nsqs   b   delay_seconds=5 # c\ns3 a\n")
    assert formatted.ok
    assert formatted.text == "architecture a\n\ns3 a\nsqs b delay_seconds=5\n"
    broken = await svc.format("s3 A\n")
    assert (broken.ok, broken.text) == (False, "s3 A\n")


async def test_print_head_and_version() -> None:
    old = graph(component(str(uuid4()), "old", "aws_sqs_queue"))
    svc, _, _ = service(head_graph(), versions={VERSION: old})
    head = await svc.print_head(ORG, ARCH, architecture_name="orders")
    assert (head.text, head.revision) == ("architecture orders\n\ns3 invoices\n", 3)
    version = await svc.print_version(ORG, ARCH, VERSION)
    assert version is not None and version.text == "sqs old\n"
    assert await svc.print_version(ORG, ARCH, uuid4()) is None


async def test_catalog_is_loaded_once_per_service() -> None:
    svc, _, catalog = service(head_graph())
    await svc.parse("s3 a\n")
    await svc.compile(ORG, ARCH, "s3 a\n")
    assert catalog.calls == 1


async def test_language_spec_lists_kinds_intents_and_a_tokenizer() -> None:
    svc, _, _ = service()
    spec = await svc.language()
    assert spec["id"] == "octo"
    tokens = {kind["token"] for kind in spec["kinds"]}
    assert {"vpc", "lambda", "rds", "s3", "sqs", "generic"} <= tokens
    lam = next(kind for kind in spec["kinds"] if kind["typeKey"] == "aws_lambda_function")
    memory = next(a for a in lam["attributes"] if a["key"] == "memory_size")
    assert memory["default"] == 512
    assert lam["parents"] == ["subnet"]
    assert {"iam-role", "log-group"} <= set(lam["companions"])
    writes = next(i for i in spec["intents"] if i["value"] == "writes_to")
    assert writes["aliases"] == ["write"]
    assert set(spec["monarch"]["tokenizer"]) == {"root", "value", "actions"}
    assert spec["keywords"] == ["architecture", "of", "was"]


async def test_public_s3_website_companions_nest_under_their_bucket() -> None:
    svc, _, _ = service()
    text = (
        "s3 site bucket=site\n"
        "  s3-website site-web\n"
        "  s3-public-access site-public-access block_public_policy=false restrict_public_buckets=false\n"
        '  s3-policy site-public-read policy="{}"\n'
    )
    result = await svc.compile(ORG, ARCH, text)
    assert result.ok, [(d.code, d.message) for d in result.diagnostics]
    adds = {op["component"]["handle"]: op["component"] for op in result.ops if op["op"] == "component.add"}
    assert {adds[h]["kind"] for h in ("site-web", "site-public-access", "site-public-read")} == {
        "aws_s3_bucket_website_configuration",
        "aws_s3_bucket_public_access_block",
        "aws_s3_bucket_policy",
    }
    assert all(adds[h].get("parentId") for h in ("site-web", "site-public-access", "site-public-read"))

    rejected = await svc.compile(ORG, ARCH, "s3 site acl=public-read\n")
    assert not rejected.ok
    assert rejected.diagnostics[0].code == "OCTO_DSL_SEM_UNKNOWN_KEY"

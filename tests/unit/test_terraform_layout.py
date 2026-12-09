"""The module layout: blocks placed in domain modules, references rewired through the root."""

import re
import uuid

import pytest

from app.modules.terraform.application.exporter import TerraformExporter
from app.modules.terraform.application.hcl import Body, Raw
from app.modules.terraform.application.layout import (
    CROSS_MODULE_CYCLE,
    Block,
    assemble,
    domain_of,
    module_address,
)
from app.modules.terraform.ports.outbound import KindRule, VersionSnapshot
from tests.unit import terraform_factories as factory
from tests.unit.test_terraform_exporter import ARCH, ORG, FakeKinds, FakeSnapshots, _snapshot

VERSIONS = 'terraform {\n  required_version = ">= 1.6"\n}\n'


def _bucket() -> Block:
    return Block("aws_s3_bucket", "docs", Body().attribute("bucket", "docs"))


def _queue() -> Block:
    return Block("aws_sqs_queue", "jobs", Body().attribute("name", "jobs"))


def _lambda(*, depends: list[str] = ()) -> Block:
    body = (
        Body()
        .attribute("function_name", "api")
        .attribute("role", Raw("aws_iam_role.api.arn"))
        .block(
            "environment",
            Body().attribute(
                "variables",
                {"BUCKET": Raw("aws_s3_bucket.docs.id"), "QUEUE": Raw("aws_sqs_queue.jobs.url")},
            ),
        )
    )
    if depends:
        body.attribute("depends_on", [Raw(item) for item in depends])
    return Block("aws_lambda_function", "api", body, "# octopoda: component=cmp_x kind=aws_lambda_function")


def _role() -> Block:
    return Block("aws_iam_role", "api", Body().attribute("name", "api"))


@pytest.mark.parametrize(
    ("kind", "domain"),
    [
        ("aws_vpc", "network"),
        ("aws_subnet", "network"),
        ("aws_security_group", "network"),
        ("aws_lambda_function", "compute"),
        ("aws_ecs_service", "compute"),
        ("aws_s3_bucket", "data"),
        ("aws_db_instance", "data"),
        ("aws_sqs_queue", "messaging"),
        ("aws_sns_topic", "messaging"),
        ("aws_apigatewayv2_route", "edge"),
        ("aws_cloudfront_distribution", "edge"),
        ("aws_lb_listener", "edge"),
        ("aws_iam_role_policy", "security"),
        ("aws_kms_key", "security"),
        ("aws_bedrockagent_agent", "ai"),
        ("aws_cloudwatch_log_group", "observability"),
        ("aws_something_new", "core"),
    ],
)
def test_domain_of(kind: str, domain: str) -> None:
    assert domain_of(kind) == domain
    assert module_address(kind, f"{kind}.x") == f"module.{domain}.{kind}.x"


def test_cross_module_references_become_outputs_variables_and_root_wiring() -> None:
    layout = assemble([_bucket(), _queue(), _role(), _lambda()], sensitive={}, versions=VERSIONS)

    compute = layout.files["modules/compute/main.tf"]
    assert "var.s3_bucket_docs_id" in compute
    assert "var.sqs_queue_jobs_url" in compute
    assert "var.iam_role_api_arn" in compute
    assert "aws_s3_bucket.docs" not in compute
    assert 'variable "s3_bucket_docs_id"' in layout.files["modules/compute/variables.tf"]
    assert 'output "s3_bucket_docs_id"' in layout.files["modules/data/outputs.tf"]
    assert "value       = aws_s3_bucket.docs.id" in layout.files["modules/data/outputs.tf"]
    root = layout.files["main.tf"]
    assert 'module "compute" {' in root
    assert re.search(r"s3_bucket_docs_id\s+= module\.data\.s3_bucket_docs_id", root)
    assert 'source = "./modules/data"' in root
    assert layout.qualified["aws_lambda_function.api"] == "module.compute.aws_lambda_function.api"
    # Root files every tree has.
    assert "region = var.region" in layout.files["providers.tf"]
    assert 'variable "region"' in layout.files["variables.tf"]
    assert layout.files["versions.tf"] == VERSIONS
    assert layout.files["modules/compute/versions.tf"] == VERSIONS
    # Root outputs surface the useful endpoints.
    assert "module.messaging.sqs_queue_jobs_url" in layout.files["outputs.tf"]


def test_references_inside_one_module_stay_direct() -> None:
    body = Body().attribute("bucket", Raw("aws_s3_bucket.docs.id"))
    layout = assemble(
        [_bucket(), Block("aws_s3_bucket_versioning", "docs", body)], sensitive={}, versions=VERSIONS
    )

    assert "bucket = aws_s3_bucket.docs.id" in layout.files["modules/data/main.tf"]
    assert "modules/data/variables.tf" not in layout.files


def test_cross_module_depends_on_is_lifted_to_the_module_call() -> None:
    layout = assemble(
        [_bucket(), _queue(), _role(), _lambda(depends=["aws_sqs_queue.jobs", "aws_iam_role.api"])],
        sensitive={},
        versions=VERSIONS,
    )

    assert "depends_on" not in layout.files["modules/compute/main.tf"]
    # compute already reads values from messaging and security, so no module depends_on is needed.
    assert "depends_on" not in layout.files["main.tf"]


def test_order_only_dependency_becomes_module_depends_on() -> None:
    topic = Block("aws_sns_topic", "events", Body().attribute("name", "events"))
    fn = Block(
        "aws_lambda_function",
        "worker",
        Body().attribute("function_name", "worker").attribute("depends_on", [Raw("aws_sns_topic.events")]),
    )

    layout = assemble([topic, fn], sensitive={}, versions=VERSIONS)

    assert "depends_on = [module.messaging]" in layout.files["main.tf"]
    assert "depends_on" not in layout.files["modules/compute/main.tf"]


def test_a_dependency_that_would_cycle_is_dropped_with_a_warning() -> None:
    # messaging reads a value from compute, so compute cannot also wait for all of messaging.
    queue = Block(
        "aws_sqs_queue", "jobs", Body().attribute("name", Raw("aws_lambda_function.worker.function_name"))
    )
    fn = Block(
        "aws_lambda_function",
        "worker",
        Body().attribute("function_name", "worker").attribute("depends_on", [Raw("aws_sqs_queue.jobs")]),
    )

    layout = assemble([queue, fn], sensitive={}, versions=VERSIONS)

    assert "depends_on" not in layout.files["main.tf"]
    assert [code for code, _ in layout.warnings] == [CROSS_MODULE_CYCLE]


def test_sensitive_variables_pass_through_the_root() -> None:
    db = Block("aws_db_instance", "main", Body().attribute("password", Raw("var.db_password")))

    layout = assemble([db], sensitive={"db_password": "redacted"}, versions=VERSIONS)

    assert "sensitive   = true" in layout.files["modules/data/variables.tf"]
    assert "db_password = var.db_password" in layout.files["main.tf"]
    assert 'variable "db_password"' in layout.files["variables.tf"]


def test_layout_is_deterministic() -> None:
    first = assemble([_bucket(), _queue(), _role(), _lambda()], sensitive={}, versions=VERSIONS)
    second = assemble([_lambda(), _role(), _queue(), _bucket()], sensitive={}, versions=VERSIONS)

    assert list(first.files) == sorted(first.files)
    assert first.files["main.tf"] == second.files["main.tf"]
    assert first.files["modules/data/outputs.tf"] == second.files["modules/data/outputs.tf"]


@pytest.fixture(scope="module")
def catalog_rules() -> dict[str, KindRule]:
    return factory.rules()


async def test_exporter_renders_a_module_tree(catalog_rules: dict[str, KindRule]) -> None:
    # Validity (fmt + init + validate) of real module trees is covered by
    # test_reference_architecture_module_layout; this import fixture also fails validate when flat.
    snapshot = _snapshot(catalog_rules)
    exporter = TerraformExporter(FakeSnapshots(snapshot), FakeKinds(catalog_rules))

    module = await exporter.render(ORG, ARCH, snapshot.version_id)

    assert module is not None
    assert "main.tf" in module.files
    assert all(address.startswith("module.") for address in module.addresses)
    assert "aws_iam_role_policy" in "".join(
        content for path, content in module.files.items() if path.startswith("modules/security/")
    )
    for item in module.diagnostics:
        if item.address and item.address.startswith("module."):
            assert item.file and item.file.startswith("modules/")
    assert "depends_on" not in module.files["main.tf"] or "module." in module.files["main.tf"]


async def test_flat_layout_is_still_available(catalog_rules: dict[str, KindRule]) -> None:
    snapshot = _snapshot(catalog_rules)
    exporter = TerraformExporter(FakeSnapshots(snapshot), FakeKinds(catalog_rules))

    module = await exporter.render(ORG, ARCH, snapshot.version_id, layout="flat")

    assert module is not None
    assert "iam.tf" in module.files
    assert not any(path.startswith("modules/") for path in module.files)


async def test_a_rename_emits_a_module_qualified_moved_block(catalog_rules: dict[str, KindRule]) -> None:
    parent = _snapshot(catalog_rules)
    renamed = [
        document
        if document.document.get("kind") != "aws_s3_bucket"
        else type(document)(
            document.revision_id,
            document.subject_id,
            "component",
            {**document.document, "handle": "invoices-v2"},
        )
        for document in parent.components
    ]
    current = VersionSnapshot(
        version_id=uuid.uuid4(),
        architecture_id=parent.architecture_id,
        seq=3,
        label="v3",
        graph_revision=3,
        graph_hash="hash2",
        status="ready",
        parent_version_id=parent.version_id,
        components=renamed,
        connections=parent.connections,
    )
    exporter = TerraformExporter(FakeSnapshots(parent, current), FakeKinds(catalog_rules))

    module = await exporter.render(ORG, ARCH, current.version_id)

    assert module is not None
    assert "to   = module.data.aws_s3_bucket.invoices-v2" in module.files["moved.tf"]


def test_findings_map_to_components_in_either_address_form() -> None:
    from app.modules.evidence.application.targets import SourceMap  # noqa: PLC0415 - evidence-side check

    component = uuid.uuid4()
    source_map = SourceMap.from_plan({"module.data.aws_s3_bucket.docs": str(component)}, {})

    assert source_map.component_for("module.data.aws_s3_bucket.docs") == component
    assert source_map.component_for("aws_s3_bucket.docs") == component
    assert source_map.component_for("aws_s3_bucket.other") is None

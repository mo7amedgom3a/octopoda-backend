"""The exporter honours a generation spec: variables, outputs, tags, backend, tfvars, tests."""

import asyncio
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest

from app.modules.terraform.application.exporter import TerraformExporter
from app.modules.terraform.application.validation import validate_module
from app.modules.terraform.domain.generation_spec import TerraformGenerationSpec
from app.modules.terraform.ports.outbound import KindRule, RevisionDocument, VersionSnapshot
from tests.unit import terraform_factories as factory
from tests.unit.test_terraform_exporter import ARCH, ORG, VERSION, FakeKinds, FakeSnapshots, _snapshot

SPEC: dict[str, Any] = {
    "versions": {"terraform": "~> 1.9", "aws": "~> 6.36"},
    "backend": {
        "type": "s3",
        "bucket": "acme-tfstate",
        "key": "orders/terraform.tfstate",
        "region": "us-east-1",
    },
    "locals": {"common_tags": {"Project": "orders", "ManagedBy": "Terraform"}},
    "variables": [
        {
            "name": "db_instance_class",
            "type": "string",
            "description": "RDS instance class of the orders database",
            "default": "db.t3.medium",
            "validation": [
                {
                    "condition": 'can(regex("^db\\\\.", var.db_instance_class))',
                    "error_message": "Must be an RDS instance class such as db.t3.medium.",
                }
            ],
            "binds": [{"component": "orders-db", "attr": "instance_class"}],
        },
        {
            "name": "lambda_memory_size",
            "type": "number",
            "description": "Memory of the orders function, in MB",
            "default": 1024,
            "binds": [{"component": "orders", "attr": "memory_size"}],
        },
    ],
    "outputs": [
        {
            "name": "orders_queue_arn",
            "description": "ARN of the orders queue",
            "component": "orders-queue",
            "attr": "arn",
        }
    ],
    "module_overrides": {"orders-queue-dlq": "data"},
    "environments": [{"name": "dev", "tfvars": {"db_instance_class": "db.t3.micro", "region": "us-east-1"}}],
    "tests": [
        {
            "name": "defaults",
            "content": (
                'mock_provider "aws" {}\n\n'
                'variables {\n  region                         = "us-east-1"\n'
                '  db_instance_orders_db_password = "placeholder"\n}\n\n'
                'run "rejects_a_bad_instance_class" {\n  command = plan\n\n'
                '  variables {\n    db_instance_class = "t3.micro"\n  }\n\n'
                "  expect_failures = [var.db_instance_class]\n}\n"
            ),
        }
    ],
    "readme": "# Orders infrastructure\n\nRun `terraform test`.",
}


@pytest.fixture(scope="module")
def catalog_rules() -> dict[str, KindRule]:
    return factory.rules()


async def _render(rules: dict[str, KindRule], spec: dict[str, Any] | None) -> Any:
    exporter = TerraformExporter(FakeSnapshots(_snapshot(rules)), FakeKinds(rules))
    parsed = TerraformGenerationSpec.model_validate(spec) if spec is not None else None
    module = await exporter.render(ORG, ARCH, VERSION, spec=parsed)
    assert module is not None
    return module


async def test_an_empty_spec_renders_exactly_like_no_spec(catalog_rules: dict[str, KindRule]) -> None:
    plain = await _render(catalog_rules, None)
    empty = await _render(catalog_rules, {})
    assert plain.files == empty.files
    assert plain.bundle_hash == empty.bundle_hash


async def test_baseline_versions_and_declarations(catalog_rules: dict[str, KindRule]) -> None:
    files = (await _render(catalog_rules, None)).files
    assert 'required_version = "~> 1.9"' in files["versions.tf"]
    assert "backend" not in files["versions.tf"]
    # every declaration is typed and described (tflint terraform_typed/documented_variables)
    for path, text in files.items():
        if path.endswith("variables.tf"):
            assert text.count("variable ") == text.count("description = "), path
            assert text.count("variable ") == text.count("type "), path
        if path.endswith("outputs.tf"):
            assert text.count("output ") == text.count("description = "), path


async def test_the_spec_shapes_the_module(catalog_rules: dict[str, KindRule]) -> None:
    module = await _render(catalog_rules, SPEC)
    files = module.files

    data = files["modules/data/main.tf"]
    assert "instance_class                  = var.db_instance_class" in data or (
        "var.db_instance_class" in data and '"db.t3.medium"' not in data
    )
    assert "var.lambda_memory_size" in files["modules/compute/main.tf"]
    # the spec moved the dead-letter queue into the data module
    assert 'resource "aws_sqs_queue" "orders-queue-dlq"' in data
    assert 'resource "aws_sqs_queue" "orders-queue-dlq"' not in files["modules/messaging/main.tf"]

    root_vars = files["variables.tf"]
    assert 'variable "db_instance_class"' in root_vars
    assert 'default     = "db.t3.medium"' in root_vars
    assert "validation {" in root_vars
    assert 'variable "db_instance_class"' in files["modules/data/variables.tf"]
    assert "validation" not in files["modules/data/variables.tf"]  # checked once, at the root
    assert re.search(r"db_instance_class\s+= var\.db_instance_class", files["main.tf"])

    assert 'output "orders_queue_arn"' in files["outputs.tf"]
    assert "module.messaging.sqs_queue_orders_queue_arn" in files["outputs.tf"]

    assert "default_tags {" in files["providers.tf"]
    assert "local.common_tags" in files["providers.tf"]
    assert 'Project   = "orders"' in files["locals.tf"]

    assert 'backend "s3" {' in files["versions.tf"]
    assert "backend" not in files["modules/data/versions.tf"]
    assert files["env/dev.tfvars"] == 'db_instance_class = "db.t3.micro"\nregion            = "us-east-1"\n'
    assert "expect_failures" in files["tests/defaults.tftest.hcl"]
    assert files["README.md"].startswith("# Orders infrastructure")
    assert not [d for d in module.diagnostics if d.code == "OCTO_TF_400_SPEC_BINDING"]


async def test_the_spec_render_is_deterministic(catalog_rules: dict[str, KindRule]) -> None:
    first = await _render(catalog_rules, SPEC)
    second = await _render(catalog_rules, SPEC)
    assert first.files == second.files
    assert first.bundle_hash == second.bundle_hash


async def test_an_unknown_handle_is_a_diagnostic_not_a_crash(catalog_rules: dict[str, KindRule]) -> None:
    spec = {"outputs": [{"name": "ghost_arn", "description": "x", "component": "ghost", "attr": "arn"}]}
    module = await _render(catalog_rules, spec)
    assert "OCTO_TF_400_SPEC_BINDING" in [d.code for d in module.diagnostics]
    assert "ghost_arn" not in module.files.get("outputs.tf", "")


QUEUE_SPEC: dict[str, Any] = {
    "locals": {"common_tags": {"Project": "jobs", "ManagedBy": "Terraform"}},
    "variables": [
        {
            "name": "queue_retention_seconds",
            "type": "number",
            "description": "How long the jobs queue keeps a message, in seconds",
            "default": 345600,
            "validation": [
                {
                    "condition": (
                        "var.queue_retention_seconds >= 60 && var.queue_retention_seconds <= 1209600"
                    ),
                    "error_message": "Retention must be between 60 seconds and 14 days.",
                }
            ],
            "binds": [{"component": "jobs", "attr": "message_retention_seconds"}],
        }
    ],
    "outputs": [
        {
            "name": "jobs_queue_arn",
            "description": "ARN of the jobs queue",
            "component": "jobs",
            "attr": "arn",
        },
        {
            "name": "jobs_queue_retention_seconds",
            "description": "Message retention of the jobs queue, in seconds",
            "component": "jobs",
            "attr": "message_retention_seconds",
        },
    ],
    "tests": [
        {
            "name": "retention",
            "content": (
                'mock_provider "aws" {}\n\n'
                'variables {\n  region = "us-east-1"\n}\n\n'
                'run "uses_the_variable" {\n  command = plan\n\n'
                "  variables {\n    queue_retention_seconds = 86400\n  }\n\n"
                "  assert {\n"
                "    condition     = output.jobs_queue_retention_seconds == 86400\n"
                '    error_message = "The variable does not reach the queue."\n'
                "  }\n}\n\n"
                'run "rejects_a_week_too_long" {\n  command = plan\n\n'
                "  variables {\n    queue_retention_seconds = 2000000\n  }\n\n"
                "  expect_failures = [var.queue_retention_seconds]\n}\n"
            ),
        }
    ],
}


def _queue_snapshot() -> VersionSnapshot:
    subject = uuid.uuid5(uuid.NAMESPACE_URL, "jobs")
    document = {
        "handle": "jobs",
        "name": "jobs",
        "kind": "aws_sqs_queue",
        "canonicalKind": "queue",
        "parentId": None,
        "ownedById": None,
        "overrides": {"name": "jobs", "message_retention_seconds": 345600},
        "tags": {},
        "ownership": None,
        "sourceRefs": [],
        "extensions": {},
        "lifecycle": "active",
    }
    return VersionSnapshot(
        version_id=VERSION,
        architecture_id=ARCH,
        seq=1,
        label="v1",
        graph_revision=1,
        graph_hash="hash",
        status="ready",
        parent_version_id=None,
        components=[RevisionDocument(uuid.uuid4(), subject, "component", document)],
        connections=[],
    )


TERRAFORM = shutil.which("terraform")
PLUGIN_CACHE = Path.home() / ".terraform.d" / "plugin-cache"


async def _terraform(workdir: Path, *args: str) -> None:
    """Run a terraform command; the shared plugin cache keeps the AWS provider to one download."""
    env = {**os.environ, "TF_IN_AUTOMATION": "1"}
    if PLUGIN_CACHE.is_dir():
        env["TF_PLUGIN_CACHE_DIR"] = str(PLUGIN_CACHE)
    run = await asyncio.to_thread(
        subprocess.run,
        [TERRAFORM or "terraform", *args, "-no-color"],
        cwd=workdir,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
        env=env,
    )
    assert run.returncode == 0, f"terraform {args[0]}:\n{run.stdout}{run.stderr}"


async def _checked(files: dict[str, str], workdir: Path) -> None:
    fmt = await validate_module(files, workdir=workdir)  # writes the files, fmt -check
    assert fmt.ok, [diagnostic.message for diagnostic in fmt.diagnostics]
    await _terraform(workdir, "init", "-backend=false", "-input=false")
    await _terraform(workdir, "validate")


async def test_the_orders_spec_module_is_fmt_clean(
    catalog_rules: dict[str, KindRule], tmp_path: Path
) -> None:
    # `terraform validate` on the orders fixture also fails without a spec (the imported Lambda
    # keeps `s3_key` without `s3_bucket`; one SG rule loses its source group), so the full
    # validate + test run uses the queue architecture below.
    module = await _render(catalog_rules, {**SPEC, "backend": {"type": "none"}})
    result = await validate_module(module.files, workdir=tmp_path / "orders")
    assert result.ok, [diagnostic.message for diagnostic in result.diagnostics]


@pytest.mark.skipif(
    TERRAFORM is None or not os.environ.get("OCTO_TF_E2E"),
    reason="needs the terraform CLI and OCTO_TF_E2E=1 (downloads the AWS provider; ~2 min)",
)
async def test_a_spec_test_file_runs_with_terraform_test(
    catalog_rules: dict[str, KindRule], tmp_path: Path
) -> None:
    """The bound variable reaches the resource through the module tree, and its validation fires."""
    rules = {"aws_sqs_queue": catalog_rules["aws_sqs_queue"]}
    exporter = TerraformExporter(FakeSnapshots(_queue_snapshot()), FakeKinds(rules))
    module = await exporter.render(
        ORG, ARCH, VERSION, spec=TerraformGenerationSpec.model_validate(QUEUE_SPEC)
    )
    assert module is not None
    workdir = tmp_path / "queue"
    await _checked(module.files, workdir)
    await _terraform(workdir, "test")

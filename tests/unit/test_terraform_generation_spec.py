"""The generation spec's structural rules (no graph needed: see test_terraform_spec_check)."""

import pytest
from pydantic import ValidationError

from app.modules.terraform.domain.generation_spec import (
    DEFAULT_TERRAFORM_VERSION,
    BackendType,
    TerraformGenerationSpec,
)


def _spec(**fields: object) -> TerraformGenerationSpec:
    return TerraformGenerationSpec.model_validate(fields)


def _variable(name: str = "db_instance_class", **fields: object) -> dict[str, object]:
    return {
        "name": name,
        "type": "string",
        "description": "RDS instance class of the orders database",
        "default": "db.t3.medium",
        "binds": [{"component": "orders-db", "attr": "instance_class"}],
        **fields,
    }


def test_empty_spec_is_valid_and_pins_versions() -> None:
    spec = TerraformGenerationSpec()
    assert spec.is_empty()
    assert spec.versions.terraform == DEFAULT_TERRAFORM_VERSION
    assert spec.backend.type is BackendType.NONE


def test_the_skill_example_parses() -> None:
    spec = _spec(
        versions={"terraform": "~> 1.9", "aws": "~> 6.36"},
        backend={"type": "s3", "bucket": "acme-tfstate", "key": "orders/terraform.tfstate"},
        locals={"common_tags": {"Project": "orders", "ManagedBy": "Terraform"}},
        variables=[
            _variable(
                validation=[
                    {
                        "condition": 'can(regex("^db\\\\.", var.db_instance_class))',
                        "error_message": "Must be an RDS instance class such as db.t3.medium.",
                    }
                ]
            )
        ],
        outputs=[
            {"name": "orders_queue_arn", "description": "ARN", "component": "orders-queue", "attr": "arn"}
        ],
        environments=[{"name": "dev", "tfvars": {"db_instance_class": "db.t3.micro", "region": "eu-west-1"}}],
        tests=[
            {"name": "defaults", "content": 'mock_provider "aws" {}\n\nrun "plan" {\n  command = plan\n}\n'}
        ],
    )
    assert spec.variables[0].binds[0].attr == "instance_class"
    assert not spec.is_empty()


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"variables": [_variable("DbClass")]}, "snake_case"),
        ({"variables": [_variable("region")]}, "reserved"),
        ({"variables": [_variable(type="object({a=string})")]}, "unsupported variable type"),
        ({"variables": [_variable(description="")]}, "at least 1 character"),
        ({"variables": [_variable(sensitive=True, default="hunter2")]}, "must not have a default"),
        ({"variables": [_variable(), _variable()]}, "duplicate variable"),
        (
            {"variables": [_variable(), _variable("db_class")]},
            "bound by both",
        ),
        ({"variables": [_variable(binds=[{"component": "db", "attr": "a/b"}])]}, "attribute path"),
        (
            {"variables": [_variable(validation=[{"condition": "true", "error_message": "bad value"}])]},
            "full sentence",
        ),
        ({"versions": {"terraform": "latest"}}, "version constraint"),
        ({"backend": {"type": "s3", "bucket": "b"}}, "bucket and key"),
        ({"backend": {"type": "none", "bucket": "b"}}, "only for an s3 backend"),
        ({"locals": {"common_tags": {"aws:createdBy": "x"}}}, "reserved prefix"),
        ({"environments": [{"name": "dev", "tfvars": {"nope": 1}}]}, "undeclared variables"),
        ({"tests": [{"name": "t", "content": 'resource "aws_s3_bucket" "x" {}'}]}, "only run"),
        ({"module_overrides": {"orders-db": "Data Tier"}}, "snake_case domain"),
        ({"extra": 1}, "Extra inputs"),
    ],
)
def test_structural_rules(fields: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _spec(**fields)


def test_types_are_normalised() -> None:
    spec = _spec(variables=[_variable(type="list( string )", default=["a"])])
    assert spec.variables[0].type == "list(string)"


def test_spec_round_trips_through_json() -> None:
    spec = _spec(variables=[_variable()], locals={"common_tags": {"Team": "orders"}})
    again = TerraformGenerationSpec.model_validate(spec.model_dump(mode="json"))
    assert again == spec

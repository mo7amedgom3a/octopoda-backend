"""A generation spec against the graph: bindings, types, wired attributes, outputs, tfvars."""

from typing import Any

import pytest

from app.modules.terraform.application import spec_check as check
from app.modules.terraform.application.exporter import RenderedComponent, component_configs
from app.modules.terraform.domain.generation_spec import TerraformGenerationSpec
from app.modules.terraform.ports.outbound import KindRule
from tests.unit import terraform_factories as factory
from tests.unit.test_terraform_exporter import FakeKinds, _snapshot


@pytest.fixture(scope="module")
def catalog_rules() -> dict[str, KindRule]:
    return factory.rules()


@pytest.fixture
async def orders(catalog_rules: dict[str, KindRule]) -> dict[str, RenderedComponent]:
    return await component_configs(_snapshot(catalog_rules), FakeKinds(catalog_rules))


def _variable(name: str, type_: str, default: Any, *binds: tuple[str, str]) -> dict[str, Any]:
    return {
        "name": name,
        "type": type_,
        "description": f"{name} of the orders stack",
        "default": default,
        "binds": [{"component": component, "attr": attr} for component, attr in binds],
    }


def _codes(spec: dict[str, Any], components: dict[str, RenderedComponent]) -> list[tuple[str, str, str]]:
    issues = check.check_spec(TerraformGenerationSpec.model_validate(spec), components)
    return [(issue.severity, issue.code, issue.path) for issue in issues]


async def test_a_good_spec_has_no_issues(orders: dict[str, RenderedComponent]) -> None:
    spec = {
        "variables": [
            _variable("db_instance_class", "string", "db.t3.medium", ("orders-db", "instance_class")),
            _variable("db_allocated_storage", "number", 20, ("orders-db", "allocated_storage")),
            _variable("db_multi_az", "bool", True, ("orders-db", "multi_az")),
            _variable("lambda_memory_size", "number", 1024, ("orders", "memory_size")),
            _variable("vpc_cidr_block", "string", "10.0.0.0/16", ("orders-vpc", "cidr_block")),
        ],
        "outputs": [
            {"name": "orders_queue_arn", "description": "ARN", "component": "orders-queue", "attr": "arn"}
        ],
        "environments": [{"name": "dev", "tfvars": {"db_multi_az": False, "region": "us-east-1"}}],
        "module_overrides": {"orders-queue-dlq": "messaging"},
    }
    assert _codes(spec, orders) == []


@pytest.mark.parametrize(
    ("variable", "code"),
    [
        (_variable("x", "string", "a", ("nope", "instance_class")), check.UNKNOWN_COMPONENT),
        (_variable("x", "string", "a", ("orders-db", "not_an_argument")), check.UNKNOWN_ATTRIBUTE),
        # the parent subnet group and the redacted password are wired by the graph
        (_variable("x", "string", "a", ("orders-db", "db_subnet_group_name")), check.WIRED_ATTRIBUTE),
        (_variable("x", "string", None, ("orders-db", "password")), check.WIRED_ATTRIBUTE),
        (_variable("x", "string", "a", ("orders-igw", "vpc_id")), check.WIRED_ATTRIBUTE),
        (_variable("x", "map(string)", {}, ("orders-db", "tags")), check.WIRED_ATTRIBUTE),
        (_variable("x", "string", "20", ("orders-db", "allocated_storage")), check.TYPE_MISMATCH),
        (_variable("x", "number", "big", ("orders-db", "allocated_storage")), check.TYPE_MISMATCH),
        (_variable("x", "string", "a", ("orders", "vpc_config")), check.BLOCK_ATTRIBUTE),
        (_variable("x", "string", "a"), check.UNUSED_VARIABLE),
    ],
)
async def test_bad_bindings_are_errors(
    orders: dict[str, RenderedComponent], variable: dict[str, Any], code: str
) -> None:
    codes = _codes({"variables": [variable]}, orders)
    assert ("error", code) in [(severity, found) for severity, found, _ in codes]


async def test_nested_attribute_paths_resolve(orders: dict[str, RenderedComponent]) -> None:
    binding = ("orders-postgres16", "parameter.0.value")
    spec = {"variables": [_variable("db_parameter", "string", "x", binding)]}
    assert _codes(spec, orders) == []


async def test_outputs_and_overrides_name_real_components(orders: dict[str, RenderedComponent]) -> None:
    spec = {
        "outputs": [
            {"name": "a", "description": "A", "component": "ghost", "attr": "arn"},
            {"name": "b", "description": "B", "component": "orders-queue", "attr": "weird_thing"},
        ],
        "module_overrides": {"ghost": "data"},
    }
    assert _codes(spec, orders) == [
        ("error", check.UNKNOWN_COMPONENT, "outputs[0]"),
        ("warning", check.UNKNOWN_OUTPUT_ATTRIBUTE, "outputs[1]"),
        ("error", check.UNKNOWN_COMPONENT, "module_overrides.ghost"),
    ]


async def test_tfvars_must_fit_the_variable_type(orders: dict[str, RenderedComponent]) -> None:
    spec = {
        "variables": [_variable("db_multi_az", "bool", True, ("orders-db", "multi_az"))],
        "environments": [{"name": "prod", "tfvars": {"db_multi_az": "yes"}}],
    }
    assert _codes(spec, orders) == [("error", check.TYPE_MISMATCH, "environments[0].tfvars.db_multi_az")]

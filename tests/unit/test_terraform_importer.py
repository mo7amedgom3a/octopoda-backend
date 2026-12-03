"""Importer: plan references become parents/edges, unknowns stay, nothing is invented."""

from typing import Any

import pytest

from app.modules.terraform.application.importer import GENERIC_KIND, build_import
from app.modules.terraform.application.sanitizer import sanitize_plan
from app.modules.terraform.ports.outbound import KindRule
from tests.unit import terraform_factories as factory


@pytest.fixture(scope="module")
def catalog_rules() -> dict[str, KindRule]:
    return factory.rules()


def _resource(
    address: str,
    type_key: str,
    *,
    after: dict[str, Any] | None = None,
    unknown: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return factory.resource(address, type_key, after=after, unknown=unknown)


def _refs(*addresses: str) -> dict[str, Any]:
    references: list[str] = []
    for address in addresses:
        references.extend([f"{address}.id", address])
    return {"references": references}


def test_reference_parent_wins_over_a_null_id(catalog_rules: dict[str, KindRule]) -> None:
    document = factory.plan(
        [
            _resource("aws_vpc.main", "aws_vpc", after={"cidr_block": "10.0.0.0/16", "id": None}),
            _resource("aws_subnet.private_a", "aws_subnet", after={"cidr_block": "10.0.1.0/24"}),
        ],
        expressions={
            "aws_subnet.private_a": {
                "vpc_id": _refs("aws_vpc.main"),
                "cidr_block": factory.expression(value="10.0.1.0/24"),
            }
        },
    )

    result = build_import(document, catalog_rules)

    subnet = next(component for component in result.components if component.type_key == "aws_subnet")
    assert subnet.parent_address == "aws_vpc.main"
    assert subnet.overrides == {"cidr_block": "10.0.1.0/24"}


def test_parent_through_a_nested_block(catalog_rules: dict[str, KindRule]) -> None:
    document = factory.plan(
        [
            _resource("aws_subnet.private_a", "aws_subnet", after={"id": None}),
            _resource(
                "aws_lambda_function.orders",
                "aws_lambda_function",
                after={"function_name": "orders", "vpc_config": [{}]},
                unknown={"vpc_config": [{"subnet_ids": True}]},
            ),
        ],
        expressions={
            "aws_lambda_function.orders": {
                "function_name": factory.expression(value="orders"),
                "vpc_config": [{"subnet_ids": _refs("aws_subnet.private_a")}],
            }
        },
    )

    result = build_import(document, catalog_rules)

    function = next(
        component for component in result.components if component.type_key == "aws_lambda_function"
    )
    assert function.parent_address == "aws_subnet.private_a"
    assert "vpc_config" not in function.overrides  # every configured attribute was unknown


def test_a_list_reference_takes_the_first_parent(catalog_rules: dict[str, KindRule]) -> None:
    document = factory.plan(
        [
            _resource("aws_subnet.public_a", "aws_subnet", after={"id": None}),
            _resource("aws_subnet.public_b", "aws_subnet", after={"id": None}),
            _resource("aws_lb.api", "aws_lb", after={"name": "orders-api"}),
        ],
        expressions={
            "aws_lb.api": {
                "name": factory.expression(value="orders-api"),
                "subnets": _refs("aws_subnet.public_a", "aws_subnet.public_b"),
            }
        },
    )

    result = build_import(document, catalog_rules)

    load_balancer = next(component for component in result.components if component.type_key == "aws_lb")
    assert load_balancer.parent_address == "aws_subnet.public_a"


def test_unknown_type_is_preserved_as_generic(catalog_rules: dict[str, KindRule]) -> None:
    document = factory.plan(
        [
            _resource(
                "aws_cloudwatch_dashboard.orders",
                "aws_cloudwatch_dashboard",
                after={"dashboard_name": "orders-ops", "dashboard_body": "{}"},
            )
        ],
        expressions={
            "aws_cloudwatch_dashboard.orders": {
                "dashboard_name": factory.expression(value="orders-ops"),
                "dashboard_body": factory.expression(value="{}"),
            }
        },
    )

    result = build_import(document, catalog_rules)

    component = result.components[0]
    assert component.kind == GENERIC_KIND
    assert component.handle == "orders-ops"
    assert component.extensions["terraform"]["type"] == "aws_cloudwatch_dashboard"
    assert component.overrides["dashboard_body"] == "{}"
    assert [entry.type for entry in result.unmapped] == ["aws_cloudwatch_dashboard"]
    assert result.coverage.generic == 1
    assert result.coverage.supported == 0


def test_a_referenced_companion_is_folded_into_its_owner(catalog_rules: dict[str, KindRule]) -> None:
    document = factory.plan(
        [
            _resource("aws_iam_role.lambda", "aws_iam_role", after={"name": "orders-lambda"}),
            _resource(
                "aws_lambda_function.orders",
                "aws_lambda_function",
                after={"function_name": "orders"},
            ),
        ],
        expressions={
            "aws_lambda_function.orders": {
                "function_name": factory.expression(value="orders"),
                "role": {"references": ["aws_iam_role.lambda.arn", "aws_iam_role.lambda"]},
            }
        },
    )

    result = build_import(document, catalog_rules)

    role = next(component for component in result.components if component.type_key == "aws_iam_role")
    assert role.owner_address == "aws_lambda_function.orders"


def test_an_ambiguous_companion_stays_top_level(catalog_rules: dict[str, KindRule]) -> None:
    document = factory.plan(
        [_resource("aws_db_subnet_group.orders", "aws_db_subnet_group", after={"name": "orders-db-subnets"})]
        + [
            _resource(
                f"aws_db_instance.{name}",
                "aws_db_instance",
                after={"identifier": name},
            )
            for name in ("primary", "replica")
        ],
        expressions={
            "aws_db_instance.primary": {
                "db_subnet_group_name": {
                    "references": ["aws_db_subnet_group.orders.name", "aws_db_subnet_group.orders"]
                }
            },
            "aws_db_instance.replica": {
                "db_subnet_group_name": {
                    "references": ["aws_db_subnet_group.orders.name", "aws_db_subnet_group.orders"]
                }
            },
        },
    )

    result = build_import(document, catalog_rules)

    group = next(component for component in result.components if component.type_key == "aws_db_subnet_group")
    assert group.owner_address is None


def test_references_become_edges_with_catalog_intents(catalog_rules: dict[str, KindRule]) -> None:
    document = factory.plan(
        [
            _resource("aws_s3_bucket.invoices", "aws_s3_bucket", after={"bucket": "orders-invoices"}),
            _resource("aws_sqs_queue.orders", "aws_sqs_queue", after={"name": "orders-queue"}),
            _resource(
                "aws_lambda_function.orders",
                "aws_lambda_function",
                after={"function_name": "orders"},
            ),
        ],
        expressions={
            "aws_lambda_function.orders": {
                "function_name": factory.expression(value="orders"),
                "s3_bucket": {"references": ["aws_s3_bucket.invoices.id", "aws_s3_bucket.invoices"]},
                "environment": [
                    {
                        "variables": {
                            "QUEUE_URL": {"references": ["aws_sqs_queue.orders.url", "aws_sqs_queue.orders"]}
                        }
                    }
                ],
            }
        },
    )

    result = build_import(document, catalog_rules)

    intents = {(edge.from_address, edge.to_address): (edge.intent, edge.actions) for edge in result.edges}
    assert intents[("aws_lambda_function.orders", "aws_s3_bucket.invoices")][0] == "reads_writes"
    assert "s3:PutObject" in intents[("aws_lambda_function.orders", "aws_s3_bucket.invoices")][1]
    assert intents[("aws_lambda_function.orders", "aws_sqs_queue.orders")] == (
        "publishes_to",
        ("sqs:SendMessage",),
    )


def test_a_parent_reference_is_not_an_edge(catalog_rules: dict[str, KindRule]) -> None:
    document = factory.plan(
        [
            _resource("aws_vpc.main", "aws_vpc", after={}),
            _resource("aws_subnet.private_a", "aws_subnet", after={}),
        ],
        expressions={"aws_subnet.private_a": {"vpc_id": _refs("aws_vpc.main")}},
    )

    result = build_import(document, catalog_rules)

    assert result.edges == []


def test_only_configured_attributes_become_overrides(catalog_rules: dict[str, KindRule]) -> None:
    document = factory.plan(
        [
            _resource(
                "aws_s3_bucket.invoices",
                "aws_s3_bucket",
                after={"bucket": "orders-invoices", "force_destroy": False, "arn": "arn:aws:s3:::x"},
            )
        ],
        expressions={"aws_s3_bucket.invoices": {"bucket": factory.expression(value="orders-invoices")}},
    )

    result = build_import(document, catalog_rules)

    assert result.components[0].overrides == {"bucket": "orders-invoices"}


def test_redacted_attributes_are_dropped_and_recorded(catalog_rules: dict[str, KindRule]) -> None:
    document = factory.plan(
        [
            _resource(
                "aws_db_instance.orders",
                "aws_db_instance",
                after={"identifier": "orders-db", "password": "***"},
            )
        ],
        expressions={
            "aws_db_instance.orders": {
                "identifier": factory.expression(value="orders-db"),
                "password": factory.expression(value="***"),
            }
        },
    )

    result = build_import(document, catalog_rules, redacted={"aws_db_instance.orders": ["password"]})

    component = result.components[0]
    assert "password" not in component.overrides
    assert component.extensions["terraform"]["redacted"] == ["password"]
    assert component.redacted == ("password",)


def test_handles_are_slugs_and_stay_unique(catalog_rules: dict[str, KindRule]) -> None:
    document = factory.plan(
        [
            _resource("aws_sqs_queue.orders", "aws_sqs_queue", after={"name": "orders_queue"}),
            _resource("aws_sqs_queue.orders_dlq", "aws_sqs_queue", after={"name": "orders-dlq"}),
            _resource(
                "aws_lambda_function.orders", "aws_lambda_function", after={"function_name": "orders-dlq"}
            ),
        ]
    )

    result = build_import(document, catalog_rules)

    handles = [component.handle for component in result.components]
    assert handles == ["orders-dlq", "orders-queue", "sqs-queue-orders-dlq"]


def test_coverage_counts_only_creatable_resources(catalog_rules: dict[str, KindRule]) -> None:
    document = factory.plan(
        [
            _resource("aws_vpc.main", "aws_vpc", after={}),
            _resource("aws_cloudwatch_dashboard.orders", "aws_cloudwatch_dashboard", after={}),
        ]
    )
    document["resource_changes"].append(
        {
            "address": "aws_vpc.old",
            "mode": "managed",
            "type": "aws_vpc",
            "name": "old",
            "change": {"actions": ["delete"], "after": None, "after_unknown": {}, "after_sensitive": {}},
        }
    )
    document["resource_changes"].append(
        {
            "address": "aws_vpc.same",
            "mode": "managed",
            "type": "aws_vpc",
            "name": "same",
            "change": {"actions": ["no-op"], "after": {}, "after_unknown": {}, "after_sensitive": {}},
        }
    )

    result = build_import(document, catalog_rules)

    assert result.coverage.total == 2
    assert result.coverage.supported == 1
    assert result.coverage.generic == 1


def test_ops_carry_temp_ids_for_parent_and_owner(catalog_rules: dict[str, KindRule]) -> None:
    document = factory.plan(
        [
            _resource("aws_vpc.main", "aws_vpc", after={}),
            _resource("aws_subnet.private_a", "aws_subnet", after={}),
        ],
        expressions={"aws_subnet.private_a": {"vpc_id": _refs("aws_vpc.main")}},
    )

    result = build_import(document, catalog_rules)

    subnet_op = next(op for op in result.ops if op["component"]["kind"] == "aws_subnet")
    vpc_op = next(op for op in result.ops if op["component"]["kind"] == "aws_vpc")
    assert subnet_op["component"]["parentId"] == vpc_op["component"]["tempId"]


def test_mapping_is_deterministic(catalog_rules: dict[str, KindRule]) -> None:
    document = factory.plan(
        [
            _resource("aws_vpc.main", "aws_vpc", after={}),
            _resource("aws_cloudwatch_dashboard.orders", "aws_cloudwatch_dashboard", after={}),
        ]
    )

    first = build_import(document, catalog_rules)
    second = build_import(document, catalog_rules)

    assert [op for op in first.ops] == [op for op in second.ops]
    assert first.coverage == second.coverage


def test_api_gateway_glue_folds_into_the_api_and_links_lambda(
    catalog_rules: dict[str, KindRule],
) -> None:
    document = factory.plan(
        [
            _resource("aws_apigatewayv2_api.api", "aws_apigatewayv2_api", after={"name": "api"}),
            _resource(
                "aws_lambda_function.fn",
                "aws_lambda_function",
                after={"function_name": "fn"},
            ),
            _resource("aws_apigatewayv2_integration.integration", "aws_apigatewayv2_integration"),
            _resource("aws_lambda_permission.permission", "aws_lambda_permission"),
        ],
        expressions={
            "aws_apigatewayv2_integration.integration": {
                "api_id": _refs("aws_apigatewayv2_api.api"),
                "integration_uri": _refs("aws_lambda_function.fn"),
            },
            "aws_lambda_permission.permission": {
                "function_name": _refs("aws_lambda_function.fn"),
                "source_arn": _refs("aws_apigatewayv2_api.api"),
            },
        },
    )

    result = build_import(document, catalog_rules)

    assert {component.type_key for component in result.components} == {
        "aws_apigatewayv2_api",
        "aws_lambda_function",
    }
    api = next(component for component in result.components if component.type_key == "aws_apigatewayv2_api")
    addresses = {ref["address"] for ref in api.source_refs}
    assert "aws_apigatewayv2_integration.integration" in addresses
    assert "aws_lambda_permission.permission" in addresses
    assert any(
        edge.from_address == "aws_apigatewayv2_api.api"
        and edge.to_address == "aws_lambda_function.fn"
        and edge.intent == "routes_to"
        for edge in result.edges
    )
    assert result.unmapped == []


def test_the_orders_infra_fixture_maps_through_the_real_catalog(
    catalog_rules: dict[str, KindRule],
) -> None:
    sanitized = sanitize_plan(factory.fixture_plan())

    result = build_import(sanitized.document, catalog_rules, redacted=sanitized.redacted)

    assert result.coverage.total == 24
    assert result.coverage.supported == 23
    assert result.coverage.generic == 1
    assert {entry.type for entry in result.unmapped} == {"aws_cloudwatch_dashboard"}
    components = {component.address: component for component in result.components}
    assert components["aws_lambda_function.orders"].parent_address == "aws_subnet.private_a"
    assert components["aws_db_instance.orders"].parent_address == "aws_db_subnet_group.orders"
    assert components["aws_iam_role.lambda"].owner_address == "aws_lambda_function.orders"
    assert components["aws_db_instance.orders"].redacted == ("password",)
    assert {edge.intent for edge in result.edges} >= {"secured_by", "publishes_to"}


def test_a_bucket_policy_folds_only_when_it_is_the_cloudfront_glue(
    catalog_rules: dict[str, KindRule],
) -> None:
    """The exporter's OAC policy is glue; a person's own bucket policy is an s3-policy component."""
    document = factory.plan(
        [
            _resource("aws_s3_bucket.site", "aws_s3_bucket", after={"bucket": "site"}),
            _resource("aws_s3_bucket.assets", "aws_s3_bucket", after={"bucket": "assets"}),
            _resource("aws_cloudfront_distribution.cdn", "aws_cloudfront_distribution", after={}),
            _resource("aws_s3_bucket_policy.public", "aws_s3_bucket_policy", after={"policy": "{}"}),
            _resource("aws_s3_bucket_policy.oac", "aws_s3_bucket_policy", after={"policy": "{}"}),
            _resource(
                "aws_s3_bucket_public_access_block.site",
                "aws_s3_bucket_public_access_block",
                after={"block_public_policy": False},
            ),
        ],
        expressions={
            "aws_s3_bucket_policy.public": {"bucket": _refs("aws_s3_bucket.site")},
            "aws_s3_bucket_policy.oac": {
                "bucket": _refs("aws_s3_bucket.assets"),
                "policy": {
                    "references": ["aws_cloudfront_distribution.cdn.arn", "aws_cloudfront_distribution.cdn"]
                },
            },
            "aws_s3_bucket_public_access_block.site": {"bucket": _refs("aws_s3_bucket.site")},
        },
    )

    result = build_import(document, catalog_rules)

    by_address = {component.address: component for component in result.components}
    assert "aws_s3_bucket_policy.oac" not in by_address
    assert "aws_s3_bucket_policy.oac" in {
        ref["address"] for ref in by_address["aws_s3_bucket.assets"].source_refs
    }
    assert by_address["aws_s3_bucket_policy.public"].kind == "aws_s3_bucket_policy"
    assert by_address["aws_s3_bucket_policy.public"].parent_address == "aws_s3_bucket.site"
    assert by_address["aws_s3_bucket_public_access_block.site"].parent_address == "aws_s3_bucket.site"

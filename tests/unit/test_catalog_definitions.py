"""Validate the definitions that ship in the repo (no database, no network).

This is the guard that keeps the catalog honest: a dangling parent, a typo in a field name, an
unknown icon or a default that does not satisfy its own schema fails here — not in a demo.
"""

from dataclasses import replace
from pathlib import Path

import pytest

from app.modules.catalog.application.catalog_set import (
    AssembledKind,
    CatalogSet,
    _validate_network,
    assemble_all,
    load_catalog_set,
    validate_catalogset,
)
from app.modules.catalog.application.definitions import ParentRule, Placement
from scripts.catalog_schema import load_kinds_file

BACKEND = Path(__file__).resolve().parents[2]
KINDS_FILE = BACKEND / "catalog" / "aws" / "kinds.yaml"
DEFINITIONS_DIR = BACKEND / "app" / "modules" / "catalog" / "definitions"


@pytest.fixture(scope="module")
def catalog() -> CatalogSet:
    kinds = load_kinds_file(KINDS_FILE)
    return load_catalog_set(
        definitions_dir=DEFINITIONS_DIR,
        provider=kinds.provider,
        generated_dir=BACKEND / "catalog" / kinds.provider / kinds.version,
        roles={spec.type_key: spec.role for spec in kinds.kinds},
        source_version=kinds.version,
    )


@pytest.fixture(scope="module")
def assembled(catalog: CatalogSet) -> dict[str, AssembledKind]:
    return assemble_all(catalog)


def test_definitions_are_valid(catalog: CatalogSet) -> None:
    assert validate_catalogset(catalog) == []


def test_every_generated_kind_has_a_definition(assembled: dict[str, AssembledKind]) -> None:
    assert len(assembled) == 70
    assert "aws_lambda_function" in assembled
    assert "aws_db_instance" in assembled
    assert "aws_sns_topic" in assembled


def test_generic_is_synthetic_with_a_free_form_schema(assembled: dict[str, AssembledKind]) -> None:
    """``generic`` is the escape hatch for unknown Terraform types (I10): no provider surface."""
    kind = assembled["generic"]
    assert kind.definition.synthetic is True
    assert kind.role == "helper"
    assert kind.attributes == []
    assert kind.schema["type"] == "object"
    assert kind.schema["additionalProperties"] is True
    assert kind.required_attrs == []
    assert kind.defaults == {}


def test_allowed_parents_carry_the_via_attribute(catalog: CatalogSet) -> None:
    """Importers need the child attribute that references the parent, not just the kind."""
    rules = {
        parent.kind: parent.via for parent in catalog.definitions["aws_subnet"].placement.allowed_parents
    }
    assert rules == {"aws_vpc": "vpc_id"}
    lambda_rules = {
        parent.kind: parent.via
        for parent in catalog.definitions["aws_lambda_function"].placement.allowed_parents
    }
    assert lambda_rules == {"aws_subnet": "vpc_config.subnet_ids"}


def test_lambda_contract(assembled: dict[str, AssembledKind]) -> None:
    kind = assembled["aws_lambda_function"]
    assert kind.required_attrs == ["function_name", "role"]
    assert kind.schema["properties"]["memory_size"]["type"] == "number"
    # Curated defaults win over the parsed provider docs (docs say 128).
    assert kind.defaults["memory_size"] == 512
    assert kind.schema["properties"]["package_type"]["enum"] == ["Zip", "Image"]
    definition = kind.definition
    assert {companion.kind for companion in definition.companions} == {
        "aws_iam_role",
        "aws_cloudwatch_log_group",
    }


def test_subnet_tier_is_a_synthetic_property(assembled: dict[str, AssembledKind]) -> None:
    tier = assembled["aws_subnet"].schema["properties"]["tier"]
    assert tier["enum"] == ["public", "private"]
    assert tier["x-octopoda"] == {"synthetic": True}
    assert "tier" in assembled["aws_subnet"].schema["properties"]


def test_containers_and_shapes(assembled: dict[str, AssembledKind]) -> None:
    vpc = assembled["aws_vpc"]
    assert vpc.definition.placement.container is True
    assert vpc.ui_hints["shape"] == "container"
    subnet = assembled["aws_subnet"]
    assert subnet.definition.placement.container is True
    assert assembled["aws_s3_bucket"].ui_hints["shape"] == "node"


def test_icons_are_aws_asset_keys(assembled: dict[str, AssembledKind]) -> None:
    for type_key, kind in assembled.items():
        icon = kind.definition.metadata.icon
        assert icon.startswith("aws/"), f"{type_key}: {icon}"
        assert kind.ui_hints["icon"] == icon


def test_published_schema_hashes_are_stable(assembled: dict[str, AssembledKind]) -> None:
    again = assemble_all(
        load_catalog_set(
            definitions_dir=DEFINITIONS_DIR,
            provider="aws",
            generated_dir=BACKEND / "catalog" / "aws" / load_kinds_file(KINDS_FILE).version,
            roles={spec.type_key: spec.role for spec in load_kinds_file(KINDS_FILE).kinds},
            source_version=load_kinds_file(KINDS_FILE).version,
        )
    )
    assert {key: value.schema_hash for key, value in assembled.items()} == {
        key: value.schema_hash for key, value in again.items()
    }


def test_unknown_parent_is_rejected(catalog: CatalogSet) -> None:
    subnet = catalog.definitions["aws_subnet"]
    broken = subnet.model_copy(
        update={
            "placement": Placement(
                container=True,
                allowed_parents=(ParentRule(kind="aws_ghost", via="vpc_id", required=True),),
            )
        }
    )
    broken_catalog = replace(catalog, definitions={**catalog.definitions, "aws_subnet": broken})
    errors = validate_catalogset(broken_catalog)
    assert any("allowedParents 'aws_ghost'" in error for error in errors)


def test_unknown_ui_field_is_rejected(catalog: CatalogSet) -> None:
    subnet = catalog.definitions["aws_subnet"]
    broken = subnet.model_copy(update={"ui": subnet.ui.model_copy(update={"field_order": ("tier", "nope")})})
    broken_catalog = replace(catalog, definitions={**catalog.definitions, "aws_subnet": broken})
    errors = validate_catalogset(broken_catalog)
    assert any("ui field 'nope'" in error for error in errors)


def test_invalid_default_is_rejected(catalog: CatalogSet) -> None:
    bucket = catalog.definitions["aws_s3_bucket"]
    broken = bucket.model_copy(
        update={"schema_": bucket.schema_.model_copy(update={"defaults": {"force_destroy": "yes"}})}
    )
    broken_catalog = replace(catalog, definitions={**catalog.definitions, "aws_s3_bucket": broken})
    with pytest.raises(ValueError, match="force_destroy"):
        assemble_all(broken_catalog)


def test_every_kind_knows_where_it_lives(assembled: dict[str, AssembledKind]) -> None:
    scopes = {name: kind.ui_hints["network"]["scope"] for name, kind in assembled.items()}
    assert {scopes[k] for k in ("aws_instance", "aws_db_instance", "aws_lb", "aws_nat_gateway")} == {"subnet"}
    assert scopes["aws_security_group"] == "vpc" and scopes["aws_vpc_endpoint"] == "vpc"
    assert scopes["aws_vpc"] == "region" and scopes["aws_s3_bucket"] == "region"
    assert scopes["aws_lambda_function"] == "region"  # outside a VPC unless it needs one
    assert scopes["aws_iam_role"] == "global"


def test_an_instance_asks_its_tier_then_how_to_reach_it(assembled: dict[str, AssembledKind]) -> None:
    questions = {q["id"]: q for q in assembled["aws_instance"].ui_hints["network"]["questions"]}
    tier = questions["tier"]
    assert [(o["id"], o.get("recommended", False)) for o in tier["options"]] == [
        ("private", True),
        ("public", False),
    ]
    assert questions["access"]["when"] == {"tier": "private"}
    assert [o["id"] for o in questions["access"]["options"]] == ["ssm", "eic", "bastion", "none"]
    assert questions["inbound"]["when"] == {"tier": "public"}
    db = {q["id"]: q for q in assembled["aws_db_instance"].ui_hints["network"]["questions"]}
    assert "security-group reference" in db["access"]["options"][0]["effect"]


def test_a_network_question_must_follow_the_answer_it_depends_on(catalog: CatalogSet) -> None:
    base = catalog.definitions["aws_instance"]
    questions = tuple(reversed(base.network.questions))  # `access` before the `tier` it depends on
    broken = base.model_copy(update={"network": base.network.model_copy(update={"questions": questions})})
    assert any("needs an earlier tier=" in error for error in _validate_network(broken, "aws_instance"))

"""Unit tests for the schema pipeline: provider docs → defaults/enums, TF types → JSON Schema."""

from typing import Any

from app.modules.catalog.application.json_schema_builder import (
    build_config_schema,
    flatten_attributes,
    required_paths,
    top_level_required,
    value_type_for_type,
)
from app.modules.catalog.domain.value_objects import ValueType
from scripts.catalog_generate import docs_document, parse_docs

DOCS = """\
# Resource: aws_lambda_function

## Example Usage

* `not_an_argument` - (Optional) Defaults to `nope`.

## Argument Reference

The following arguments are required:

* `function_name` - (Required) Unique name for the function.

The following arguments are optional:

* `memory_size` - (Optional) Amount of memory in MB. Defaults to `128`. See Limits.
* `architectures` - (Optional) Architecture. Default is `["x86_64"]`.
  Valid values are `["x86_64"]` and `["arm64"]`.
* `package_type` - (Optional) Package type. Valid values are `Zip` and `Image`. Defaults to `Zip`.

## Attribute Reference

* `arn` - (Optional) Ignored. Defaults to `arn`.
"""


def _attr(
    tf_type: Any,
    *,
    required: bool = False,
    optional: bool = False,
    computed: bool = False,
    sensitive: bool = False,
    deprecated: bool = False,
) -> dict[str, Any]:
    return {
        "tfType": tf_type,
        "required": required,
        "optional": optional,
        "computed": computed,
        "sensitive": sensitive,
        "deprecated": deprecated,
        "description": None,
    }


KIND: dict[str, Any] = {
    "typeKey": "aws_example",
    "attributes": {
        "name": _attr("string", required=True),
        "count": _attr("number", optional=True),
        "secret": _attr("string", optional=True, sensitive=True),
        "arn": _attr("string", computed=True),
        "old_flag": _attr("bool", optional=True, deprecated=True),
        "tags": _attr(["map", "string"], optional=True),
    },
    "blocks": {
        "ingress": {
            "nesting": "set",
            "minItems": 0,
            "maxItems": None,
            "attributes": {
                "from_port": _attr("number", required=True),
                "protocol": _attr("string", optional=True),
            },
            "blocks": {},
        },
        "config": {
            "nesting": "list",
            "minItems": 1,
            "maxItems": 1,
            "attributes": {"subnet_ids": _attr(["set", "string"], required=True)},
            "blocks": {},
        },
        "output_only": {
            "nesting": "single",
            "minItems": 0,
            "maxItems": None,
            "attributes": {"arn": _attr("string", computed=True)},
            "blocks": {},
        },
    },
}


def test_parse_docs_extracts_defaults_and_scalar_enums() -> None:
    parsed = parse_docs(DOCS)
    assert parsed["defaults"] == {"memory_size": 128, "architectures": ["x86_64"], "package_type": "Zip"}
    # Array literals are not expressible as an `enum` keyword and are dropped.
    assert parsed["enums"] == {"package_type": ["Zip", "Image"]}


def test_docs_document_only_keeps_known_inputs() -> None:
    doc_kind: dict[str, Any] = {
        "typeKey": "aws_lambda_function",
        "sourceVersion": "6.36.0",
        "attributes": {
            "memory_size": _attr("number", optional=True),
            "package_type": _attr("string", optional=True),
            "arn": _attr("string", computed=True),
        },
        "blocks": {},
    }
    document = docs_document(doc_kind, DOCS)
    # Inputs documented with a parseable default keep it; computed-only attributes never do.
    assert document["defaults"] == {"memory_size": 128, "package_type": "Zip"}
    assert document["enums"] == {"package_type": ["Zip", "Image"]}
    assert "not_an_argument" not in document["defaults"]
    assert "arn" not in document["defaults"]
    assert document["ignoredDefaults"] == ["architectures"]


def test_schema_includes_inputs_and_excludes_computed_and_deprecated() -> None:
    schema = build_config_schema(KIND)
    properties = schema["properties"]
    assert schema["additionalProperties"] is False
    assert sorted(schema["required"]) == ["config", "name"]
    assert "arn" not in properties  # computed-only
    assert "old_flag" not in properties  # deprecated
    assert properties["tags"] == {"type": "object", "additionalProperties": {"type": "string"}}


def test_blocks_are_annotated_for_hcl_rendering() -> None:
    """A schema consumer must be able to tell `environment { ... }` from `tags = {...}`."""
    schema = build_config_schema(KIND)
    assert schema["properties"]["ingress"]["x-tf-block"] == "set"
    assert schema["properties"]["config"]["x-tf-block"] == "list"
    assert "x-tf-block" not in schema["properties"]["tags"]


def test_nested_blocks_become_arrays_with_bounds() -> None:
    schema = build_config_schema(KIND)
    ingress = schema["properties"]["ingress"]
    assert ingress["type"] == "array"
    assert ingress["uniqueItems"] is True
    assert ingress["items"]["properties"]["from_port"]["type"] == "number"
    assert ingress["items"]["additionalProperties"] is False
    config = schema["properties"]["config"]
    assert config["minItems"] == 1
    assert config["maxItems"] == 1
    # A block with only computed children is output-only.
    assert "output_only" not in schema["properties"]


def test_required_paths_and_top_level() -> None:
    schema = build_config_schema(KIND)
    assert top_level_required(schema) == ["config", "name"]
    assert required_paths(schema) == [
        "config",
        "config.subnet_ids",
        "ingress.from_port",
        "name",
    ]


def test_flatten_attributes_keeps_computed_and_deprecated() -> None:
    rows = {row["path"]: row for row in flatten_attributes(KIND)}
    assert set(rows) == {
        "name",
        "count",
        "secret",
        "arn",
        "old_flag",
        "tags",
        "ingress.from_port",
        "ingress.protocol",
        "config.subnet_ids",
        "output_only.arn",
    }
    assert rows["secret"]["sensitive"] is True
    assert rows["arn"]["computed"] is True
    assert rows["old_flag"]["deprecated"] is True
    assert rows["tags"]["value_type"] == "map"
    assert rows["config.subnet_ids"]["value_type"] == "array"


def test_value_types() -> None:
    assert value_type_for_type("string") is ValueType.STRING
    assert value_type_for_type("number") is ValueType.NUMBER
    assert value_type_for_type("bool") is ValueType.BOOL
    assert value_type_for_type(["list", "string"]) is ValueType.ARRAY
    assert value_type_for_type(["set", "string"]) is ValueType.ARRAY
    assert value_type_for_type(["map", "string"]) is ValueType.MAP
    assert value_type_for_type(["object", {"a": "string"}]) is ValueType.OBJECT

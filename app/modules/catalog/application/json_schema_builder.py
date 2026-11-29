"""Turn a trimmed Terraform attribute tree into a JSON Schema config contract.

Input is **layer A** (``catalog/aws/<version>/<kind>.attributes.json``, produced by
``scripts.catalog_schema``). Output is the JSON Schema stored in
``catalog.resource_schema_versions.json_schema`` plus the flattened attribute paths stored in
``catalog.resource_attributes``.

Rules (see definitions/README.md and the catalog build plan):

- the JSON Schema is the **full input surface**: every non-deprecated attribute that is not
  computed-only, including nested blocks; ``additionalProperties: false`` at every object level,
  because Terraform also rejects unknown arguments;
- computed-only attributes are outputs — they stay in layer A for import/export mapping but never
  appear in the input schema;
- deprecated attributes are kept in layer A (imports preserve them) and excluded from the schema;
- no defaults and no enums are invented here: those come from the curated definition or the
  provider docs, never from the provider schema.
"""

from typing import Any

from app.modules.catalog.domain.value_objects import ValueType

JSON_SCHEMA_DRAFT = "https://json-schema.org/draft/2020-12/schema"
DESCRIPTION_LIMIT = 240

_TYPE_ARITY = 2

_PRIMITIVES: dict[str, str] = {
    "string": "string",
    "number": "number",
    "bool": "boolean",
}


def is_input(attr: dict[str, Any]) -> bool:
    """True when the attribute can be set by a user (required or optional)."""
    return bool(attr.get("optional") or attr.get("required"))


def is_deprecated(attr: dict[str, Any]) -> bool:
    return bool(attr.get("deprecated"))


def json_schema_for_type(tf_type: Any) -> dict[str, Any]:
    """Render a Terraform type expression (JSON from `providers schema -json`) as JSON Schema."""
    if not isinstance(tf_type, list) or len(tf_type) != _TYPE_ARITY:
        primitive = _PRIMITIVES.get(str(tf_type))
        return {"type": primitive} if primitive else {}
    kind, element = tf_type
    if kind in {"list", "set"}:
        schema: dict[str, Any] = {"type": "array", "items": json_schema_for_type(element)}
        if kind == "set":
            schema["uniqueItems"] = True
        return schema
    if kind == "map":
        return {"type": "object", "additionalProperties": json_schema_for_type(element)}
    if kind == "object":
        if not isinstance(element, dict):
            return {"type": "object", "additionalProperties": False}
        return {
            "type": "object",
            "additionalProperties": False,
            "properties": {name: json_schema_for_type(sub) for name, sub in element.items()},
        }
    return {}


def value_type_for_type(tf_type: Any) -> ValueType:
    """Map a Terraform type expression to the catalog's ``ValueType`` enum."""
    if isinstance(tf_type, list) and len(tf_type) == _TYPE_ARITY:
        if tf_type[0] in {"list", "set"}:
            return ValueType.ARRAY
        if tf_type[0] == "map":
            return ValueType.MAP
        return ValueType.OBJECT
    return {
        "string": ValueType.STRING,
        "number": ValueType.NUMBER,
        "bool": ValueType.BOOL,
    }.get(str(tf_type), ValueType.OBJECT)


def _description(attr: dict[str, Any]) -> dict[str, str]:
    text = attr.get("description")
    if not text:
        return {}
    return {"description": text[:DESCRIPTION_LIMIT]}


def _object_schema(
    attributes: dict[str, Any],
    blocks: dict[str, Any],
    required: list[str],
) -> dict[str, Any]:
    properties: dict[str, Any] = {}
    for name, attr in attributes.items():
        if is_deprecated(attr) or not is_input(attr):
            continue
        properties[name] = {**json_schema_for_type(attr["tfType"]), **_description(attr)}
        if attr.get("required"):
            required.append(name)
    for name, block in blocks.items():
        if not block_has_input(block):
            continue
        properties[name] = _block_schema(block)
        if int(block.get("minItems") or 0) >= 1:
            required.append(name)
    schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
    }
    if required:
        schema["required"] = required
    return schema


def block_has_input(block: dict[str, Any]) -> bool:
    """True when a block carries at least one settable attribute (else it is output-only)."""
    attributes = block.get("attributes", {}).values()
    if any(is_input(attr) and not is_deprecated(attr) for attr in attributes):
        return True
    return any(block_has_input(sub) for sub in block.get("blocks", {}).values())


def _block_schema(block: dict[str, Any]) -> dict[str, Any]:
    inner = _object_schema(block.get("attributes") or {}, block.get("blocks") or {}, required=[])
    nesting = block.get("nesting") or "list"
    min_items = int(block.get("minItems") or 0)
    max_items = block.get("maxItems")
    # `x-tf-block` is the only way a JSON Schema consumer can tell a nested HCL block
    # (`environment { variables = ... }`) from an object-typed argument (`tags = {...}`).
    if nesting == "single":
        return {**inner, "x-tf-block": "single"}
    if nesting == "map":
        return {"type": "object", "additionalProperties": inner, "x-tf-block": "map"}
    schema: dict[str, Any] = {
        "type": "array",
        "items": inner,
        "x-tf-block": "set" if nesting == "set" else "list",
    }
    if nesting == "set":
        schema["uniqueItems"] = True
    if min_items:
        schema["minItems"] = min_items
    if max_items is not None:
        schema["maxItems"] = int(max_items)
    return schema


def build_config_schema(kind_document: dict[str, Any]) -> dict[str, Any]:
    """Full input JSON Schema for one kind."""
    schema = {
        "$schema": JSON_SCHEMA_DRAFT,
        **_object_schema(
            kind_document.get("attributes") or {},
            kind_document.get("blocks") or {},
            required=[],
        ),
    }
    return schema


def top_level_required(schema: dict[str, Any]) -> list[str]:
    """Required inputs at the root of the kind (e.g. ``function_name``, ``role``).

    ``required_attrs`` stores these, not the nested ones: a nested requirement (``vpc_config.
    subnet_ids``) only applies when its parent block is used, and the JSON Schema already encodes
    that conditional rule. ``required_paths`` below lists them all for validation/tests.
    """
    return sorted(schema.get("required") or [])


def required_paths(schema: dict[str, Any]) -> list[str]:
    """Every required path, including requirements nested inside blocks."""
    paths: list[str] = []

    def walk(node: dict[str, Any], prefix: str) -> None:
        for name in node.get("required") or []:
            paths.append(f"{prefix}{name}")
        for name, prop in (node.get("properties") or {}).items():
            walk_prop(prop, f"{prefix}{name}")

    def walk_prop(prop: dict[str, Any], path: str) -> None:
        if prop.get("type") == "array":
            walk(prop.get("items") or {}, f"{path}.")
        elif prop.get("type") == "object":
            if "additionalProperties" in prop and isinstance(prop["additionalProperties"], dict):
                return
            walk(prop, f"{path}.")

    walk(schema, "")
    return sorted(paths)


def flatten_attributes(kind_document: dict[str, Any]) -> list[dict[str, Any]]:
    """Every attribute path (inputs, computed-only and deprecated) for resource_attributes rows."""
    rows: list[dict[str, Any]] = []

    def walk(attributes: dict[str, Any], blocks: dict[str, Any], prefix: str) -> None:
        for name, attr in attributes.items():
            tf_type = attr.get("tfType")
            rows.append(
                {
                    "path": f"{prefix}{name}",
                    "value_type": value_type_for_type(tf_type).value,
                    "sensitive": bool(attr.get("sensitive")),
                    "computed": bool(attr.get("computed")),
                    "required": bool(attr.get("required")),
                    "deprecated": bool(attr.get("deprecated")),
                }
            )
        for name, block in blocks.items():
            walk(block.get("attributes") or {}, block.get("blocks") or {}, f"{prefix}{name}.")

    walk(kind_document.get("attributes") or {}, kind_document.get("blocks") or {}, "")
    return rows

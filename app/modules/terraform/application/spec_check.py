"""Check a generation spec against the graph and the catalog before anything is rendered.

The spec's own model enforces structure (snake_case names, Terraform types, unique names). This
pass needs the architecture: every binding points at an attribute the component's catalog schema
accepts, that the exporter does not already wire (parents, companions, security groups, edges,
redacted secrets, tags), and whose schema type matches the variable's type. Outputs and module
overrides name real components; defaults and tfvars fit their variable's type.

Errors block approval (and send the planner back to repair); warnings are shown to the reviewer.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from app.modules.terraform.application.exporter import RenderedComponent
from app.modules.terraform.application.hcl import Raw
from app.modules.terraform.domain.generation_spec import TerraformGenerationSpec
from app.modules.terraform.ports.inbound import SpecIssue

UNKNOWN_COMPONENT = "unknown_component"
UNKNOWN_ATTRIBUTE = "unknown_attribute"
WIRED_ATTRIBUTE = "wired_attribute"
TYPE_MISMATCH = "type_mismatch"
UNUSED_VARIABLE = "unused_variable"
UNKNOWN_OUTPUT_ATTRIBUTE = "unknown_output_attribute"
BLOCK_ATTRIBUTE = "block_attribute"

#: Attributes every AWS resource (or nearly every one) exports even though they are computed-only
#: and so absent from the input schema. Anything else unknown is a warning: `terraform validate`
#: in the sandbox has the final word.
COMMON_COMPUTED = frozenset(
    {
        "id",
        "arn",
        "name",
        "url",
        "endpoint",
        "address",
        "port",
        "dns_name",
        "domain_name",
        "hosted_zone_id",
        "zone_id",
        "invoke_arn",
        "function_name",
        "qualified_arn",
        "api_endpoint",
        "execution_arn",
        "bucket",
        "bucket_regional_domain_name",
        "stream_arn",
        "reader_endpoint",
        "repository_url",
        "public_ip",
        "private_ip",
        "cidr_block",
        "key_id",
        "version",
    }
)

#: Attributes a spec must not bind even when the schema allows it.
NEVER_BIND = frozenset({"tags", "tags_all", "depends_on"})


def check_spec(spec: TerraformGenerationSpec, components: Mapping[str, RenderedComponent]) -> list[SpecIssue]:
    issues: list[SpecIssue] = []
    types = {variable.name: variable.type for variable in spec.variables}
    for index, variable in enumerate(spec.variables):
        where = f"variables[{index}]"
        if not variable.binds:
            issues.append(
                SpecIssue(
                    "error",
                    UNUSED_VARIABLE,
                    where,
                    f"{variable.name} binds no attribute; tflint rejects unused variables",
                )
            )
        if variable.default is not None and not _fits(variable.default, variable.type):
            issues.append(
                SpecIssue(
                    "error",
                    TYPE_MISMATCH,
                    f"{where}.default",
                    f"default {variable.default!r} is not a {variable.type}",
                )
            )
        for b_index, binding in enumerate(variable.binds):
            issues.extend(
                _check_binding(
                    f"{where}.binds[{b_index}]",
                    variable.type,
                    binding.component,
                    binding.attr,
                    components,
                )
            )
    for index, output in enumerate(spec.outputs):
        where = f"outputs[{index}]"
        component = components.get(output.component)
        if component is None:
            issues.append(_unknown(where, output.component))
            continue
        top = output.attr.split(".", 1)[0]
        if top not in _properties(component) and top not in COMMON_COMPUTED:
            issues.append(
                SpecIssue(
                    "warning",
                    UNKNOWN_OUTPUT_ATTRIBUTE,
                    where,
                    f"{component.kind} may not export {output.attr}; terraform validate will tell",
                )
            )
    for handle in spec.module_overrides:
        if handle not in components:
            issues.append(_unknown(f"module_overrides.{handle}", handle))
    for index, environment in enumerate(spec.environments):
        for name, value in environment.tfvars.items():
            expected = types.get(name, "string")  # `region` is the only undeclared key allowed
            if value is not None and not _fits(value, expected):
                issues.append(
                    SpecIssue(
                        "error",
                        TYPE_MISMATCH,
                        f"environments[{index}].tfvars.{name}",
                        f"{value!r} is not a {expected}",
                    )
                )
    return issues


def errors(issues: Sequence[SpecIssue]) -> list[SpecIssue]:
    return [issue for issue in issues if issue.severity == "error"]


def _check_binding(  # noqa: PLR0911 - one return per rejection reason
    where: str,
    var_type: str,
    handle: str,
    attr: str,
    components: Mapping[str, RenderedComponent],
) -> list[SpecIssue]:
    component = components.get(handle)
    if component is None:
        return [_unknown(where, handle)]
    if attr.split(".", 1)[0] in NEVER_BIND:
        return [
            SpecIssue(
                "error",
                WIRED_ATTRIBUTE,
                where,
                f"{attr} is set by the exporter; use locals.common_tags for tags",
            )
        ]
    schema = _schema_at(_properties(component), attr)
    if schema is None:
        return [
            SpecIssue(
                "error",
                UNKNOWN_ATTRIBUTE,
                where,
                f"{attr} is not an argument of {component.kind}",
            )
        ]
    if schema.get("x-tf-block"):
        return [
            SpecIssue(
                "error",
                BLOCK_ATTRIBUTE,
                where,
                f"{attr} is a nested block; bind one of its attributes instead",
            )
        ]
    if attr in component.redacted or _wired(component.config, attr):
        return [
            SpecIssue(
                "error",
                WIRED_ATTRIBUTE,
                where,
                f"{handle}.{attr} is wired by the graph (a reference or a redacted secret); do not bind it",
            )
        ]
    expected = _terraform_type(schema)
    if expected is not None and expected != var_type:
        return [
            SpecIssue(
                "error",
                TYPE_MISMATCH,
                where,
                f"{component.kind}.{attr} is {expected}, the variable is {var_type}",
            )
        ]
    return []


def _unknown(where: str, handle: str) -> SpecIssue:
    return SpecIssue("error", UNKNOWN_COMPONENT, where, f"no component with handle {handle!r}")


def _properties(component: RenderedComponent) -> Mapping[str, Any]:
    schema = component.rule.schema or {}
    properties = schema.get("properties")
    return properties if isinstance(properties, dict) else {}


def _schema_at(properties: Mapping[str, Any], path: str) -> Mapping[str, Any] | None:
    """The JSON schema of ``path`` (``root_block_device.0.volume_size``); ``None`` if unknown."""
    node: Mapping[str, Any] | None = None
    current = properties
    parts = path.split(".")
    for index, part in enumerate(parts):
        if part.isdigit():
            if node is None or not (node.get("type") == "array" or node.get("x-tf-block") in {"list", "set"}):
                return None
            item = node.get("items") or {}
            current = item.get("properties") or {}
            continue
        node = current.get(part)
        if not isinstance(node, dict):
            return None
        if index < len(parts) - 1:
            if node.get("type") == "array" or node.get("x-tf-block") in {"list", "set"}:
                current = (node.get("items") or {}).get("properties") or {}
            else:
                current = node.get("properties") or {}
    return node


def _wired(config: Mapping[str, Any], path: str) -> bool:
    """True when the exporter puts a reference (``Raw``) at ``path`` or anywhere under it."""
    node: Any = config
    for part in path.split("."):
        if isinstance(node, list):
            if not node:
                return False
            node = node[int(part)] if part.isdigit() and int(part) < len(node) else node[0]
            if part.isdigit():
                continue
        if not isinstance(node, Mapping) or part not in node:
            return False
        node = node[part]
    return has_reference(node)


def has_reference(value: Any) -> bool:
    """True when ``value`` is or contains an HCL reference the exporter injected (``Raw``)."""
    if isinstance(value, Raw):
        return True
    if isinstance(value, Mapping):
        return any(has_reference(item) for item in value.values())
    if isinstance(value, list):
        return any(has_reference(item) for item in value)
    return False


def _terraform_type(schema: Mapping[str, Any]) -> str | None:
    kind = schema.get("type")
    if isinstance(kind, list):  # ["string", "null"]
        kind = next((item for item in kind if item != "null"), None)
    if kind == "string":
        return "string"
    if kind in {"number", "integer"}:
        return "number"
    if kind == "boolean":
        return "bool"
    if kind == "array":
        inner = _terraform_type(schema.get("items") or {})
        container = "set" if schema.get("uniqueItems") else "list"
        return f"{container}({inner})" if inner in {"string", "number", "bool"} else None
    if kind == "object":
        inner = schema.get("additionalProperties")
        if isinstance(inner, dict):
            value = _terraform_type(inner)
            return f"map({value})" if value in {"string", "number", "bool"} else None
    return None


def _fits(value: Any, tf_type: str) -> bool:
    if tf_type == "string":
        return isinstance(value, str)
    if tf_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if tf_type == "bool":
        return isinstance(value, bool)
    if tf_type.startswith(("list(", "set(")):
        inner = tf_type[tf_type.index("(") + 1 : -1]
        return isinstance(value, list) and all(_fits(item, inner) for item in value)
    if tf_type.startswith("map("):
        inner = tf_type[4:-1]
        return isinstance(value, dict) and all(_fits(item, inner) for item in value.values())
    return True


__all__ = [
    "BLOCK_ATTRIBUTE",
    "TYPE_MISMATCH",
    "UNKNOWN_ATTRIBUTE",
    "UNKNOWN_COMPONENT",
    "UNKNOWN_OUTPUT_ATTRIBUTE",
    "UNUSED_VARIABLE",
    "WIRED_ATTRIBUTE",
    "SpecIssue",
    "check_spec",
    "errors",
    "has_reference",
]

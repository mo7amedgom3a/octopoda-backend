"""``plan.json`` → component/edge ops. Pure: no I/O, no database, no clock.

The importer never trusts ``id`` values (a pre-apply plan has ``id: null`` for every new resource):
it resolves containment and edges through ``configuration…expressions.<attr>.references``, which are
Terraform addresses. That is also why the same code works for a re-import of an existing stack.

Unknown resource types become a ``generic`` component with their attributes kept in ``overrides``
(the synthetic kind's schema is free-form) and the Terraform type in ``extensions``; they are listed
in ``unmapped`` so the report and the UI can offer a classification. Nothing is dropped.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from app.modules.terraform.application.dto import (
    ImportPlan,
    MappedComponent,
    MappedEdge,
)
from app.modules.terraform.domain.value_objects import Coverage, UnmappedResource
from app.modules.terraform.ports.outbound import KindRule

GENERIC_KIND = "generic"

#: Terraform resources that are compiler glue, not graph components: fold them into the owner
#: (the first referenced candidate kind) and use their references to infer the owner's edge.
_SUPPORT_TYPES: dict[str, tuple[str, ...]] = {
    "aws_apigatewayv2_integration": ("aws_apigatewayv2_api",),
    "aws_apigatewayv2_route": ("aws_apigatewayv2_api",),
    "aws_apigatewayv2_stage": ("aws_apigatewayv2_api",),
    "aws_lambda_permission": (
        "aws_apigatewayv2_api",
        "aws_sns_topic",
        "aws_cloudwatch_event_rule",
        "aws_lambda_function",
    ),
    "aws_sns_topic_subscription": ("aws_sns_topic",),
    "aws_sqs_queue_policy": ("aws_sqs_queue",),
    "aws_cloudwatch_event_target": ("aws_cloudwatch_event_rule",),
    "aws_cloudfront_origin_access_control": ("aws_cloudfront_distribution",),
    "aws_s3_bucket_policy": ("aws_s3_bucket",),
    "aws_s3_bucket_versioning": ("aws_s3_bucket",),
    "aws_s3_bucket_server_side_encryption_configuration": ("aws_s3_bucket",),
    "aws_acm_certificate_validation": ("aws_acm_certificate",),
    "aws_bedrockagent_agent_knowledge_base_association": ("aws_bedrockagent_agent",),
    "aws_iam_role_policy": ("aws_iam_role",),
    "aws_iam_role_policy_attachment": ("aws_iam_role",),
}

#: Glue types that are also catalog kinds: they are glue only when they reference this kind
#: (the exporter's CloudFront OAC bucket policy); otherwise they import as their own component.
_GLUE_ONLY_WHEN_REFERENCING: dict[str, str] = {
    "aws_s3_bucket_policy": "aws_cloudfront_distribution",
}

#: When several intents are allowed for a pair, prefer the most specific flow.
_INTENT_PRIORITY: tuple[str, ...] = (
    "reads_writes",
    "writes_to",
    "reads_from",
    "publishes_to",
    "subscribes_to",
    "triggers",
    "routes_to",
    "secured_by",
    "uses_identity",
    "attaches_to",
    "depends_on",
)

_ACTIONS = frozenset({"create", "update"})
_SLUG_INVALID = re.compile(r"[^a-z0-9-]+")
_SLUG_DASHES = re.compile(r"-{2,}")


@dataclass(frozen=True, slots=True)
class _Resource:
    address: str
    module: str | None
    type: str
    name: str
    after: dict[str, Any]
    after_unknown: dict[str, Any]
    expressions: dict[str, Any]


@dataclass
class _Index:
    resources: list[_Resource]
    by_address: dict[str, _Resource] = field(default_factory=dict)
    by_id: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.by_address = {resource.address: resource for resource in self.resources}
        self.by_id = {
            value: resource.address
            for resource in self.resources
            if isinstance(value := resource.after.get("id"), str) and value
        }


def build_import(
    plan: Mapping[str, Any],
    kinds: Mapping[str, KindRule | None],
    *,
    redacted: Mapping[str, Iterable[str]] | None = None,
) -> ImportPlan:
    """Map one plan document into ops + a coverage report. ``kinds`` is the catalog snapshot."""
    index = _Index(_resources(plan))
    redacted_by_address = {address: set(paths) for address, paths in (redacted or {}).items()}

    components: list[MappedComponent] = []
    unmapped: list[UnmappedResource] = []
    owners: dict[str, str] = {}
    parents: dict[str, str | None] = {}
    references: dict[str, set[str]] = {}

    handles: dict[str, str] = {}
    for resource in index.resources:
        rule = kinds.get(resource.type)
        kind = resource.type if rule is not None else GENERIC_KIND
        handle = _handle(resource, handles)
        handles[handle] = resource.address
        parent = _parent(resource, rule, index)
        parents[resource.address] = parent
        references[resource.address] = _references(resource, index)
        overrides, tags, dropped = _overrides(
            resource, rule, redacted_by_address.get(resource.address, set())
        )
        if rule is None and resource.type not in _SUPPORT_TYPES:
            unmapped.append(
                UnmappedResource(
                    address=resource.address,
                    type=resource.type,
                    reason="resource type is not in the catalog",
                )
            )
        components.append(
            MappedComponent(
                temp_id=f"c{len(components)}",
                address=resource.address,
                type_key=resource.type,
                kind=kind,
                handle=handle,
                overrides=overrides,
                tags=tags,
                parent_address=parent,
                owner_address=None,
                source_refs=[
                    {
                        "type": "terraform",
                        "address": resource.address,
                        "module": resource.module,
                    }
                ],
                extensions=_extensions(resource, dropped),
                redacted=dropped,
            )
        )

    components, unmapped = _fold_support(components, unmapped, references)
    owners = _ownership(components, parents, references, kinds)
    components = [replace(component, owner_address=owners.get(component.address)) for component in components]

    edges = _edges(components, references, kinds, owners)
    coverage = Coverage(
        supported=sum(1 for component in components if component.kind != GENERIC_KIND),
        generic=sum(1 for component in components if component.kind == GENERIC_KIND),
        total=len(components),
    )
    unmapped.sort(key=lambda entry: entry.address)
    ops = _ops(components, edges)
    return ImportPlan(
        components=components,
        edges=edges,
        coverage=coverage,
        unmapped=unmapped,
        ops=ops,
    )


# --- indexing ----------------------------------------------------------------------------------


def _resources(plan: Mapping[str, Any]) -> list[_Resource]:
    expressions = _configuration_expressions(plan)
    changes = plan.get("resource_changes")
    if not isinstance(changes, list):
        return []
    resources: list[_Resource] = []
    for change in changes:
        if not isinstance(change, dict):
            continue
        address = change.get("address")
        body = change.get("change")
        if not isinstance(address, str) or not isinstance(body, dict):
            continue
        actions = body.get("actions") or change.get("actions") or []
        if not isinstance(actions, list) or not (_ACTIONS & {str(action) for action in actions}):
            continue
        after = body.get("after")
        after_unknown = body.get("after_unknown")
        module = change.get("module_address")
        resources.append(
            _Resource(
                address=address,
                module=str(module) if isinstance(module, str) and module else None,
                type=str(change.get("type") or ""),
                name=str(change.get("name") or ""),
                after=dict(after) if isinstance(after, dict) else {},
                after_unknown=dict(after_unknown) if isinstance(after_unknown, dict) else {},
                expressions=expressions.get(address, {}),
            )
        )
    resources.sort(key=lambda resource: resource.address)
    return resources


def _configuration_expressions(plan: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    configuration = plan.get("configuration")
    if not isinstance(configuration, dict):
        return {}
    root = configuration.get("root_module")
    if not isinstance(root, dict):
        return {}
    collected: dict[str, dict[str, Any]] = {}
    _collect_expressions(root, "", collected)
    return collected


def _collect_expressions(
    module: Mapping[str, Any], prefix: str, collected: dict[str, dict[str, Any]]
) -> None:
    resources = module.get("resources")
    if isinstance(resources, list):
        for resource in resources:
            if not isinstance(resource, dict) or not isinstance(resource.get("address"), str):
                continue
            candidate = f"{prefix}{resource['address']}"
            expressions = resource.get("expressions")
            if not isinstance(expressions, dict):
                collected.setdefault(candidate, {})
            elif candidate not in collected:
                collected[candidate] = expressions
    calls = module.get("module_calls")
    if isinstance(calls, dict):
        for name in sorted(calls):
            call = calls[name]
            if not isinstance(call, dict):
                continue
            child = call.get("module")
            if isinstance(child, dict):
                _collect_expressions(child, f"{prefix}module.{name}.", collected)


# --- mapping -----------------------------------------------------------------------------------


def _overrides(
    resource: _Resource,
    rule: KindRule | None,
    redacted: set[str],
) -> tuple[dict[str, Any], dict[str, str], tuple[str, ...]]:
    properties = _properties(rule)
    configured = resource.expressions or None
    overrides: dict[str, Any] = {}
    tags: dict[str, str] = {}
    dropped: list[str] = []
    for key in sorted(resource.after):
        value = resource.after[key]
        if value is None or resource.after_unknown.get(key) is True:
            continue
        if _is_redacted(key, redacted):
            dropped.append(key)
            continue
        # Only arguments the configuration actually sets: `after` also carries provider defaults
        # for optional+computed attributes, which must not become authored overrides.
        if configured is not None and key not in configured:
            continue
        if key == "tags" and isinstance(value, dict):
            tags = {str(name): str(tag) for name, tag in value.items() if isinstance(tag, str)}
            continue
        if properties is not None and key not in properties:
            continue
        expression = configured.get(key) if configured is not None else None
        normalized = _normalize(value, (properties or {}).get(key), expression)
        # A block whose every configured attribute is unknown (`environment: [{}]`) carries no
        # information: keeping it would author an empty block.
        if not _has_content(normalized) and resource.after_unknown.get(key):
            continue
        overrides[key] = normalized
    return overrides, tags, tuple(dropped)


def _properties(rule: KindRule | None) -> dict[str, Any] | None:
    if rule is None or not isinstance(rule.schema, dict):
        return None
    properties = rule.schema.get("properties")
    return properties if isinstance(properties, dict) else {}


def _normalize(value: Any, prop: Any, expression: Any = None) -> Any:
    """Reshape a plan value to the schema's shape and keep only configured arguments.

    A single-nesting block is a list in ``plan.json`` (``environment: [{"variables": ...}]``) and
    an object in the kind's JSON Schema, so the value is flattened here. Nested keys are filtered by
    the configuration expression as well, otherwise provider defaults leak into the overrides.
    """
    if not isinstance(prop, dict):
        return value
    kind = prop.get("type")
    if kind == "array" and isinstance(value, list):
        return [_normalize(item, prop.get("items"), expression) for item in value]
    if kind == "object":
        return _normalize_object(value, prop, expression)
    return value


def _normalize_object(value: Any, prop: dict[str, Any], expression: Any) -> Any:
    if isinstance(value, list):
        if len(value) == 1:
            return _normalize_object(value[0], prop, expression)
        return [_normalize_object(item, prop, expression) for item in value]
    if not isinstance(value, dict):
        return value
    nested = prop.get("properties")
    if not isinstance(nested, dict) or not nested:
        return value
    configured = _expression_keys(expression)
    return {
        key: _normalize(item, nested[key], _expression_item(expression, key))
        for key, item in value.items()
        if key in nested and item is not None and (configured is None or key in configured)
    }


def _expression_keys(expression: Any) -> set[str] | None:
    node = _expression_item(expression, None)
    return set(node) if isinstance(node, dict) else None


def _expression_item(expression: Any, key: str | None) -> Any:
    node = expression
    if isinstance(node, list):
        node = node[0] if node else None
    if key is None:
        return node
    return node.get(key) if isinstance(node, dict) else None


def _has_content(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_has_content(item) for item in value.values())
    if isinstance(value, list):
        return any(_has_content(item) for item in value)
    return value is not None


def _is_redacted(key: str, redacted: set[str]) -> bool:
    return key in redacted or any(path.startswith(f"{key}.") for path in redacted)


def _extensions(resource: _Resource, redacted: tuple[str, ...]) -> dict[str, Any]:
    terraform: dict[str, Any] = {"type": resource.type, "address": resource.address}
    if redacted:
        terraform["redacted"] = list(redacted)
    return {"terraform": terraform}


# --- references and containment ----------------------------------------------------------------


def _parent(resource: _Resource, rule: KindRule | None, index: _Index) -> str | None:
    if rule is None:
        return None
    for parent_rule in rule.parents:
        if parent_rule.via is None:
            continue
        for reference in _references_at(resource.expressions, parent_rule.via):
            address = _target(reference, index)
            if address is not None and index.by_address[address].type == parent_rule.kind:
                return address
        literal = _literal_at(resource.after, parent_rule.via)
        if isinstance(literal, str) and literal in index.by_id:
            address = index.by_id[literal]
            if index.by_address[address].type == parent_rule.kind:
                return address
    return None


def _references(resource: _Resource, index: _Index) -> set[str]:
    targets: set[str] = set()
    for reference in _collect_references(resource.expressions):
        address = _target(reference, index)
        if address is not None and address != resource.address:
            targets.add(address)
    for value in resource.after.values():
        for candidate in _strings(value):
            if candidate in index.by_id and index.by_id[candidate] != resource.address:
                targets.add(index.by_id[candidate])
    return targets


def _collect_references(node: Any) -> list[str]:
    found: list[str] = []
    if isinstance(node, dict):
        references = node.get("references")
        if isinstance(references, list):
            return [str(item) for item in references]
        for value in node.values():
            found.extend(_collect_references(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_collect_references(item))
    return found


def _references_at(expressions: Mapping[str, Any], path: str) -> list[str]:
    node: Any = expressions
    for segment in path.split("."):
        if isinstance(node, list):
            node = node[0] if node else None
        if not isinstance(node, dict):
            return []
        node = node.get(segment)
    return _collect_references(node)


def _literal_at(after: Mapping[str, Any], path: str) -> Any:
    node: Any = after
    for segment in path.split("."):
        if isinstance(node, list):
            node = node[0] if node else None
        if not isinstance(node, dict):
            return None
        node = node.get(segment)
    if isinstance(node, list) and len(node) == 1:
        return node[0]
    return node


def _strings(node: Any) -> Iterable[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)


def _target(reference: str, index: _Index) -> str | None:
    """``aws_vpc.main.id`` → ``aws_vpc.main`` (module-prefixed addresses included)."""
    parts = reference.split(".")
    for cut in range(len(parts) - 1, 1, -1):
        candidate = ".".join(parts[:cut])
        if candidate in index.by_address:
            return candidate
    return None


def _fold_support(
    components: list[MappedComponent],
    unmapped: list[UnmappedResource],
    references: dict[str, set[str]],
) -> tuple[list[MappedComponent], list[UnmappedResource]]:
    """Fold compiler-glue resources into their owning component.

    The glue still carries the references that prove the owner→target edge (API Gateway
    integration → Lambda, SNS subscription → queue, EventBridge target → Lambda). Its Terraform
    address is preserved on the owner's ``sourceRefs``.
    """
    kinds_of = {component.address: component.type_key for component in components}

    def is_glue(component: MappedComponent) -> bool:
        if component.type_key not in _SUPPORT_TYPES:
            return False
        marker = _GLUE_ONLY_WHEN_REFERENCING.get(component.type_key)
        return marker is None or any(
            kinds_of.get(target) == marker for target in references.get(component.address, set())
        )

    support = {component.address: component for component in components if is_glue(component)}
    if not support:
        return components, unmapped
    by_address = {component.address: component for component in components}
    folded: set[str] = set()
    for address, item in sorted(support.items()):
        owner_address = _support_owner(item, references, by_address)
        if owner_address is None:
            unmapped.append(
                UnmappedResource(
                    address=address,
                    type=item.type_key,
                    reason="compiler-glue resource has no owning catalog component",
                )
            )
            continue
        folded.add(address)
        for target in references.get(address, set()):
            if target != owner_address and target not in support:
                references.setdefault(owner_address, set()).add(target)
        owner = by_address[owner_address]
        by_address[owner_address] = replace(owner, source_refs=[*owner.source_refs, *item.source_refs])
    kept = [
        by_address.get(component.address, component)
        for component in components
        if component.address not in folded
    ]
    return kept, unmapped


def _support_owner(
    item: MappedComponent,
    references: Mapping[str, set[str]],
    by_address: Mapping[str, MappedComponent],
) -> str | None:
    for owner_kind in _SUPPORT_TYPES[item.type_key]:
        for target in sorted(references.get(item.address, set())):
            component = by_address.get(target)
            if component is not None and component.type_key == owner_kind:
                return target
    return None


def _ownership(
    components: list[MappedComponent],
    parents: Mapping[str, str | None],
    references: Mapping[str, set[str]],
    kinds: Mapping[str, KindRule | None],
) -> dict[str, str]:
    """Fold a referenced companion (or a companion contained by its owner) into ``ownedById``.

    Two passes: a companion referenced by two owners is *ambiguous* and stays top-level, so the
    decision does not depend on component order.
    """
    claims: dict[str, set[str]] = {}
    for owner in components:
        rule = kinds.get(owner.type_key)
        if rule is None:
            continue
        for companion_type in rule.companions:
            for candidate in components:
                if candidate.type_key != companion_type or candidate.address == owner.address:
                    continue
                if (
                    candidate.address in references.get(owner.address, set())
                    or parents.get(candidate.address) == owner.address
                ):
                    claims.setdefault(candidate.address, set()).add(owner.address)
    return {address: next(iter(owners)) for address, owners in claims.items() if len(owners) == 1}


def _edges(
    components: list[MappedComponent],
    references: Mapping[str, set[str]],
    kinds: Mapping[str, KindRule | None],
    owners: Mapping[str, str],
) -> list[MappedEdge]:
    by_address = {component.address: component for component in components}
    parents = {component.address: component.parent_address for component in components}
    found: dict[tuple[str, str], MappedEdge] = {}
    for component in components:
        rule = kinds.get(component.type_key)
        if rule is None or component.kind == GENERIC_KIND:
            continue
        for target_address in sorted(references.get(component.address, set())):
            target = by_address.get(target_address)
            if target is None or target.kind == GENERIC_KIND:
                continue
            if target_address == parents.get(component.address):
                continue
            if (
                owners.get(target_address) == component.address
                or owners.get(component.address) == target_address
            ):
                continue
            picked = _pick_intent(rule, target.type_key)
            if picked is None:
                continue
            intent, actions = picked
            key = (component.address, target_address)
            if key in found:
                continue
            found[key] = MappedEdge(
                temp_id=f"e{len(found)}",
                from_address=component.address,
                to_address=target_address,
                intent=intent,
                actions=actions,
            )
    return sorted(found.values(), key=lambda edge: (edge.from_address, edge.to_address, edge.intent))


def _pick_intent(rule: KindRule, target_type: str) -> tuple[str, tuple[str, ...]] | None:
    options = [edge for edge in rule.connections if edge.kind == target_type]
    if not options:
        return None
    for intent in _INTENT_PRIORITY:
        if any(intent in option.intents for option in options):
            actions = tuple(
                sorted(
                    {action for option in options if intent in option.intents for action in option.actions}
                )
            )
            return intent, actions
    first = options[0]
    if not first.intents:
        return None
    return first.intents[0], tuple(sorted(first.actions))


# --- ops ---------------------------------------------------------------------------------------


def _ops(components: list[MappedComponent], edges: list[MappedEdge]) -> list[dict[str, Any]]:
    by_address = {component.address: component for component in components}
    ops: list[dict[str, Any]] = []
    for component in components:
        draft: dict[str, Any] = {
            "tempId": component.temp_id,
            "handle": component.handle,
            "name": component.tags.get("Name") or component.handle,
            "kind": component.kind,
            "overrides": component.overrides,
            "tags": component.tags,
            "sourceRefs": component.source_refs,
            "extensions": component.extensions,
        }
        if component.parent_address is not None:
            draft["parentId"] = by_address[component.parent_address].temp_id
        if component.owner_address is not None:
            draft["ownedById"] = by_address[component.owner_address].temp_id
        ops.append({"op": "component.add", "component": draft})
    for edge in edges:
        ops.append(
            {
                "op": "edge.add",
                "edge": {
                    "tempId": edge.temp_id,
                    "fromId": by_address[edge.from_address].temp_id,
                    "toId": by_address[edge.to_address].temp_id,
                    "intent": edge.intent,
                    "actions": list(edge.actions),
                },
            }
        )
    return ops


# --- handles -----------------------------------------------------------------------------------


#: Attributes that name a resource in Terraform better than its block label.
_NAME_ATTRIBUTES: tuple[str, ...] = (
    "name",
    "function_name",
    "bucket",
    "identifier",
    "dashboard_name",
)


def _handle(resource: _Resource, taken: Mapping[str, str]) -> str:
    candidate = _resource_name(resource)
    base = _slug(candidate)
    if base not in taken:
        return base
    prefixed = _slug(f"{resource.type.removeprefix('aws_')}-{candidate}")
    if prefixed not in taken:
        return prefixed
    suffix = 2
    while f"{prefixed}-{suffix}" in taken:
        suffix += 1
    return f"{prefixed}-{suffix}"


def _resource_name(resource: _Resource) -> str:
    for attribute in _NAME_ATTRIBUTES:
        value = resource.after.get(attribute)
        if isinstance(value, str) and value:
            return value
    tags = resource.after.get("tags")
    if isinstance(tags, dict):
        name = tags.get("Name")
        if isinstance(name, str) and name:
            return name
    return resource.name


def _slug(value: str) -> str:
    slug = _SLUG_INVALID.sub("-", value.strip().lower().replace("_", "-"))
    slug = _SLUG_DASHES.sub("-", slug).strip("-")
    if not slug:
        return "resource"
    if slug[0].isdigit():
        return f"r-{slug}"
    return slug[:128]


__all__ = ["GENERIC_KIND", "build_import"]

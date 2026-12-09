"""Load, validate and assemble catalog definitions into the rows the catalog stores.

Three inputs:

1. ``definitions/_canonical.yaml`` — cloud-neutral categories and kinds;
2. ``definitions/<provider>/_taxonomy.yaml`` — provider, scopes, regions, categories, services;
3. ``definitions/<provider>/*.yaml`` — one curated overlay per kind.

Plus the generated Terraform surface (``catalog/<provider>/<version>/<kind>.attributes.json`` and
``docs/<kind>.docs.json``).

The result of :func:`assemble` is everything the seeder needs for one kind: the JSON Schema, the
defaults, the required inputs, the UI hints and the flattened attribute rows. Nothing here touches
the database, so the whole pipeline is unit-testable.
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from app.modules.catalog.application.definitions import (
    CanonicalTaxonomy,
    ResourceDefinition,
    Taxonomy,
)
from app.modules.catalog.application.json_schema_builder import (
    build_config_schema,
    flatten_attributes,
    top_level_required,
)
from app.modules.catalog.domain.value_objects import ResourceShape, UiHints

SCOPE_LEVELS = {"global", "account", "region", "zone"}
_API_VERSION = "octopoda.io/v1alpha1"


@dataclass(frozen=True, slots=True)
class CatalogSet:
    taxonomy: Taxonomy
    canonical: CanonicalTaxonomy
    definitions: dict[str, ResourceDefinition]
    attributes: dict[str, dict[str, Any]]
    docs: dict[str, dict[str, Any]]
    roles: dict[str, str]
    source_version: str

    def type_keys(self) -> set[str]:
        return set(self.definitions)


@dataclass(frozen=True, slots=True)
class AssembledKind:
    """Everything the catalog stores for one kind."""

    definition: ResourceDefinition
    role: str
    schema: dict[str, Any]
    defaults: dict[str, Any]
    required_attrs: list[str]
    ui_hints: dict[str, Any]
    schema_hash: str
    attributes: list[dict[str, Any]]


# --- loading ---------------------------------------------------------------------------------


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a mapping at the top level")
    return data


def load_taxonomy(path: Path) -> Taxonomy:
    return Taxonomy.model_validate(_read_yaml(path))


def load_canonical(path: Path) -> CanonicalTaxonomy:
    return CanonicalTaxonomy.model_validate(_read_yaml(path))


def load_definitions(directory: Path) -> dict[str, ResourceDefinition]:
    definitions: dict[str, ResourceDefinition] = {}
    for path in sorted(directory.glob("*.yaml")):
        if path.name.startswith("_"):
            continue
        definition = ResourceDefinition.model_validate(_read_yaml(path))
        name = definition.metadata.name
        if name in definitions:
            raise ValueError(f"{path}: duplicate kind {name}")
        if definition.api_version != _API_VERSION:
            raise ValueError(f"{path}: unsupported apiVersion {definition.api_version!r}")
        if definition.terraform.resource != name:
            raise ValueError(
                f"{path}: terraform.resource {definition.terraform.resource!r} must equal "
                f"metadata.name {name!r} (decision D1: Terraform-aligned kind ids)"
            )
        definitions[name] = definition
    if not definitions:
        raise ValueError(f"{directory}: no definitions found")
    return definitions


def load_attributes(directory: Path) -> dict[str, dict[str, Any]]:
    attributes: dict[str, dict[str, Any]] = {}
    for path in sorted(directory.glob("*.attributes.json")):
        kind = json.loads(path.read_text(encoding="utf-8"))
        attributes[kind["typeKey"]] = kind
    return attributes


def load_docs(directory: Path) -> dict[str, dict[str, Any]]:
    docs: dict[str, dict[str, Any]] = {}
    if not directory.is_dir():
        return docs
    for path in sorted(directory.glob("*.docs.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        docs[document["typeKey"]] = document
    return docs


def load_catalog_set(
    *,
    definitions_dir: Path,
    provider: str,
    generated_dir: Path,
    roles: dict[str, str],
    source_version: str,
) -> CatalogSet:
    canonical = load_canonical(definitions_dir / "_canonical.yaml")
    taxonomy = load_taxonomy(definitions_dir / provider / "_taxonomy.yaml")
    definitions = load_definitions(definitions_dir / provider)
    attributes = load_attributes(generated_dir)
    docs = load_docs(generated_dir / "docs")
    return CatalogSet(
        taxonomy=taxonomy,
        canonical=canonical,
        definitions=definitions,
        attributes=attributes,
        docs=docs,
        roles=roles,
        source_version=source_version,
    )


# --- validation ------------------------------------------------------------------------------


def _dotted_paths(attributes: dict[str, Any]) -> set[str]:
    return {row["path"] for row in flatten_attributes(attributes)}


def validate_catalogset(catalog: CatalogSet) -> list[str]:
    """Structural + semantic validation. Returns a list of human-readable errors."""
    errors: list[str] = []
    defined = set(catalog.definitions)
    generated = set(catalog.attributes)
    synthetic = {name for name, definition in catalog.definitions.items() if definition.synthetic}
    if missing := sorted(defined - generated - synthetic):
        errors.append(f"no generated attributes for kinds: {', '.join(missing)}")
    if extra := sorted(generated - defined):
        errors.append(f"generated kinds without a definition: {', '.join(extra)}")
    if orphan := sorted(synthetic & generated):
        errors.append(f"synthetic kind with a generated snapshot: {', '.join(orphan)}")
    for name, definition in sorted(catalog.definitions.items()):
        errors.extend(_validate_definition(catalog, name, definition))
    errors.extend(_validate_taxonomy(catalog))
    return errors


def _validate_definition(catalog: CatalogSet, name: str, definition: ResourceDefinition) -> list[str]:
    errors = _validate_identity(catalog, name, definition)
    kind_doc = catalog.attributes.get(name)
    if kind_doc is None:
        # A synthetic kind has no provider surface: relations/overlays cannot be checked against
        # attributes it does not have, but companions and connections still reference real kinds.
        errors.extend(_validate_companions(catalog, name, definition))
        errors.extend(_validate_connections(catalog, name, definition))
        return errors
    paths = _dotted_paths(kind_doc)
    errors.extend(_validate_relations(catalog, name, definition, paths))
    errors.extend(_validate_network(definition, name))
    errors.extend(_validate_companions(catalog, name, definition))
    errors.extend(_validate_connections(catalog, name, definition))
    errors.extend(_validate_overlay(catalog, name, definition, kind_doc, paths))
    return errors


def _validate_identity(catalog: CatalogSet, name: str, definition: ResourceDefinition) -> list[str]:
    meta = definition.metadata
    services = {service.slug for service in catalog.taxonomy.services}
    canonical_kinds = {kind.id for kind in catalog.canonical.canonical_kinds}
    scope_levels = {level.id for level in catalog.taxonomy.scope_levels}
    provider = catalog.taxonomy.provider.id
    errors: list[str] = []
    if meta.name != name:
        errors.append(f"{name}: metadata.name mismatch")
    if meta.provider != provider:
        errors.append(f"{name}: provider {meta.provider!r} not {provider!r}")
    if meta.service not in services:
        errors.append(f"{name}: unknown service {meta.service!r}")
    if meta.canonical_kind not in canonical_kinds:
        errors.append(f"{name}: unknown canonical kind {meta.canonical_kind!r}")
    if meta.scope_level not in SCOPE_LEVELS or meta.scope_level not in scope_levels:
        errors.append(f"{name}: invalid scopeLevel {meta.scope_level!r}")
    if not meta.icon:
        errors.append(f"{name}: missing icon")
    return errors


def _validate_relations(
    catalog: CatalogSet, name: str, definition: ResourceDefinition, paths: set[str]
) -> list[str]:
    errors: list[str] = []
    for path in definition.replace_on:
        if path not in paths:
            errors.append(f"{name}: replaceOn {path!r} is not an attribute")
    for parent in definition.placement.allowed_parents:
        if parent.kind not in catalog.definitions:
            errors.append(f"{name}: allowedParents {parent.kind!r} is not a defined kind")
        # `via` is an attribute of the CHILD that points at the parent (subnet.vpc_id).
        if parent.via and parent.via not in paths:
            errors.append(f"{name}: allowedParents {parent.kind!r} via {parent.via!r} unknown")
    return errors


def _validate_companions(catalog: CatalogSet, name: str, definition: ResourceDefinition) -> list[str]:
    errors: list[str] = []
    seen: set[str] = set()
    for companion in definition.companions:
        if companion.kind not in catalog.definitions:
            errors.append(f"{name}: companion {companion.kind!r} is not a defined kind")
        key = f"{companion.kind}:{companion.handle}"
        if key in seen:
            errors.append(f"{name}: duplicate companion {key}")
        seen.add(key)
        if not companion.handle.strip():
            errors.append(f"{name}: companion {companion.kind!r} has an empty handle")
    return errors


def _validate_connections(catalog: CatalogSet, name: str, definition: ResourceDefinition) -> list[str]:
    errors: list[str] = []
    for side in (*definition.connections.outbound, *definition.connections.inbound):
        target = side.to or side.from_
        if target is None:
            errors.append(f"{name}: connection without to/from")
        elif target not in catalog.definitions:
            errors.append(f"{name}: connection to unknown kind {target!r}")
        if side.to and side.from_:
            errors.append(f"{name}: connection declares both to and from")
    return errors


def _validate_overlay(
    catalog: CatalogSet,
    name: str,
    definition: ResourceDefinition,
    kind_doc: dict[str, Any],
    paths: set[str],
) -> list[str]:
    properties = _schema_properties(definition, kind_doc, catalog.docs.get(name))
    base_properties = set(build_config_schema(kind_doc).get("properties") or {})
    known = set(properties)
    overlay = definition.schema_
    errors: list[str] = []
    for field_name in (*definition.ui.field_order, *definition.ui.fields):
        if field_name not in known:
            errors.append(f"{name}: ui field {field_name!r} is not a schema property")
    for overlay_name in (*overlay.defaults, *overlay.enums):
        if overlay_name not in known:
            errors.append(f"{name}: overlay for unknown property {overlay_name!r}")
    for extra_name, extra_schema in overlay.extra.items():
        if extra_name in base_properties:
            errors.append(f"{name}: extra property {extra_name!r} already exists")
        if "type" not in extra_schema:
            errors.append(f"{name}: extra property {extra_name!r} has no type")
    for required_name in overlay.require:
        if required_name not in known:
            errors.append(f"{name}: require {required_name!r} is not a schema property")
    doc_entries = catalog.docs.get(name) or {}
    for doc_name in (*doc_entries.get("defaults", {}), *doc_entries.get("enums", {})):
        if doc_name not in known and doc_name not in paths:
            errors.append(f"{name}: parsed docs mention unknown property {doc_name!r}")
    return errors


def _validate_taxonomy(catalog: CatalogSet) -> list[str]:
    canonical_categories = {category.id for category in catalog.canonical.canonical_categories}
    errors: list[str] = []
    for category in catalog.taxonomy.provider_categories:
        if category.canonical not in canonical_categories:
            errors.append(f"provider category {category.slug!r}: unknown canonical category")
    for kind in catalog.canonical.canonical_kinds:
        if kind.category not in canonical_categories:
            errors.append(f"canonical kind {kind.id!r}: unknown category {kind.category!r}")
    return errors


def _schema_properties(
    definition: ResourceDefinition,
    kind_doc: dict[str, Any],
    docs: dict[str, Any] | None,
) -> dict[str, Any]:
    base = build_config_schema(kind_doc)
    properties: dict[str, Any] = dict(base.get("properties") or {})
    for name, spec in (docs or {}).get("enums", {}).items():
        if name in properties:
            _apply_enum(properties, name, list(spec))
    for name, values in definition.schema_.enums.items():
        if name in properties:
            _apply_enum(properties, name, list(values))
    properties.update(definition.schema_.extra)
    return properties


def _apply_enum(properties: dict[str, Any], name: str, values: list[Any]) -> None:
    prop = properties.get(name)
    if not isinstance(prop, dict):
        return
    if prop.get("type") == "string":
        prop["enum"] = values
    elif prop.get("type") == "array":
        items = prop.get("items")
        if isinstance(items, dict) and items.get("type") == "string":
            items["enum"] = values


# --- assembly --------------------------------------------------------------------------------


def schema_hash(schema: dict[str, Any]) -> str:
    payload = json.dumps(schema, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def assemble(catalog: CatalogSet, name: str) -> AssembledKind:
    """Build the stored documents for one kind. Validation must have passed."""
    definition = catalog.definitions[name]
    kind_doc = None if definition.synthetic else catalog.attributes[name]
    docs = catalog.docs.get(name) or {}

    if kind_doc is None:
        schema = _synthetic_schema(definition)
        properties = dict(schema.get("properties") or {})
    else:
        schema = build_config_schema(kind_doc)
        properties = schema.setdefault("properties", {})
    for prop_name, values in docs.get("enums", {}).items():
        _apply_enum(properties, prop_name, list(values))
    for prop_name, values in definition.schema_.enums.items():
        _apply_enum(properties, prop_name, list(values))
    for extra_name, extra_schema in definition.schema_.extra.items():
        properties[extra_name] = {**extra_schema, "x-octopoda": {"synthetic": True}}

    required = set(schema.get("required") or [])
    required.update(definition.schema_.require)
    if required:
        schema["required"] = sorted(required)

    defaults: dict[str, Any] = {}
    for source in (docs.get("defaults") or {}, definition.schema_.defaults):
        for key, value in source.items():
            if key in properties:
                defaults[key] = value
    _validate_defaults(defaults, properties, name)

    hints = UiHints(
        shape=ResourceShape(definition.ui.shape)
        if definition.ui.shape
        else (ResourceShape.CONTAINER if definition.placement.container else ResourceShape.NODE),
        icon=definition.metadata.icon,
        default_size=definition.ui.default_size,
        color=definition.ui.color,
        fields={
            field: hint.model_dump(by_alias=True, exclude_none=True)
            for field, hint in definition.ui.fields.items()
        },
    )
    ui_hints = hints.model_dump(by_alias=True, exclude_none=True)
    ui_hints["fieldOrder"] = list(definition.ui.field_order)
    ui_hints["canonicalKind"] = definition.metadata.canonical_kind
    ui_hints["displayName"] = definition.metadata.display_name
    # Curated placement knowledge travels with the version like the rest of the authoring hints.
    ui_hints["network"] = network_profile(definition)

    return AssembledKind(
        definition=definition,
        role=definition.role or catalog.roles.get(name, "primary"),
        schema=schema,
        defaults=defaults,
        required_attrs=top_level_required(schema),
        ui_hints=ui_hints,
        schema_hash=schema_hash(schema),
        attributes=flatten_attributes(kind_doc) if kind_doc is not None else [],
    )


_SUBNET_PARENTS = frozenset({"aws_subnet", "aws_db_subnet_group"})
_VPC_PARENTS = frozenset({"aws_vpc", "aws_security_group", "aws_route_table"})


def network_scope(definition: ResourceDefinition) -> str:
    """``global`` / ``region`` / ``vpc`` / ``subnet``: declared, else derived from the parents."""
    if definition.network.scope is not None:
        return definition.network.scope
    parents = {parent.kind for parent in definition.placement.allowed_parents}
    if parents & _SUBNET_PARENTS:
        return "subnet"
    if parents & _VPC_PARENTS:
        return "vpc"
    return "global" if definition.metadata.scope_level == "global" else "region"


def network_profile(definition: ResourceDefinition) -> dict[str, Any]:
    profile = definition.network.model_dump(by_alias=True, exclude_none=True)
    profile["scope"] = network_scope(definition)
    return profile


def _validate_network(definition: ResourceDefinition, name: str) -> list[str]:
    errors: list[str] = []
    asked: dict[str, set[str]] = {}
    for question in definition.network.questions:
        ids = [option.id for option in question.options]
        if question.id in asked:
            errors.append(f"{name}: network question {question.id!r} is repeated")
        if len(ids) < 2 or len(set(ids)) != len(ids):  # noqa: PLR2004 - a choice needs two options
            errors.append(f"{name}: network question {question.id!r} needs 2+ distinct options")
        if sum(option.recommended for option in question.options) > 1:
            errors.append(f"{name}: network question {question.id!r} recommends more than one option")
        for earlier, value in question.when.items():
            if value not in asked.get(earlier, set()):
                errors.append(f"{name}: network question {question.id!r} needs an earlier {earlier}={value}")
        asked[question.id] = set(ids)
    return errors


def _synthetic_schema(definition: ResourceDefinition) -> dict[str, Any]:
    """Free-form input schema for a kind with no provider surface (``generic``).

    ``additionalProperties: true`` is the point: an imported unknown resource keeps whatever
    Terraform attributes it had, and the warehouse must accept them without a catalog contract.
    """
    properties: dict[str, Any] = {}
    for extra_name, extra_schema in definition.schema_.extra.items():
        properties[extra_name] = {**extra_schema, "x-octopoda": {"synthetic": True}}
    schema: dict[str, Any] = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": True,
    }
    if properties:
        schema["properties"] = properties
    return schema


def _validate_defaults(defaults: dict[str, Any], properties: dict[str, Any], name: str) -> None:
    for key, value in defaults.items():
        prop = properties[key]
        try:
            Draft202012Validator(prop).validate(value)
        except ValidationError as exc:
            raise ValueError(f"{name}: default for {key!r} is invalid: {exc.message}") from exc


def assemble_all(catalog: CatalogSet) -> dict[str, AssembledKind]:
    return {name: assemble(catalog, name) for name in sorted(catalog.definitions)}

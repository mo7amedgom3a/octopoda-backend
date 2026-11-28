"""Catalog value objects: taxonomy enums and the documents stored in catalog rows."""

from enum import StrEnum
from typing import Any

from app.shared.entity import Document


class ValueType(StrEnum):
    """Shape of a catalog attribute value.

    ``ARRAY``/``MAP``/``OBJECT`` describe container attributes generated from the provider schema
    (``resource_attributes.value_type`` is a varchar, so adding members needs no migration).
    """

    INT = "int"
    NUMBER = "number"
    BOOL = "bool"
    STRING = "string"
    ENUM = "enum"
    DURATION = "duration"
    SIZE = "size"
    ARRAY = "array"
    MAP = "map"
    OBJECT = "object"


class ProviderStatus(StrEnum):
    ACTIVE = "active"
    BETA = "beta"
    PLANNED = "planned"


class ServiceLifecycle(StrEnum):
    PREVIEW = "preview"
    GA = "ga"
    DEPRECATED = "deprecated"
    RETIRED = "retired"


class ResourceRole(StrEnum):
    PRIMARY = "primary"
    ATTACHMENT = "attachment"
    POLICY = "policy"
    HELPER = "helper"


class MappingFidelity(StrEnum):
    EXACT = "exact"
    CLOSE = "close"
    PARTIAL = "partial"


class ResourceShape(StrEnum):
    """How a kind renders (ui-contract.md): container, node or hybrid."""

    CONTAINER = "container"
    NODE = "node"
    HYBRID = "hybrid"


class UiHints(Document):
    """Per-schema UI hints that drive the backend-driven inspector and canvas rendering."""

    shape: ResourceShape = ResourceShape.NODE
    icon: str | None = None
    groups: list[str] = []
    default_size: dict[str, int] | None = None  # {"width": 200, "height": 64}
    color: dict[str, str] | None = None  # {"background", "border", "text"}
    fields: dict[str, dict[str, Any]] = {}  # per-attribute widget hints


class AttributeTransform(Document):
    """Converts a provider attribute value to the canonical attribute (unit/enum mapping)."""

    kind: str  # 'unit' | 'enum' | 'parse'
    params: dict[str, Any] = {}


class InjectTemplate(Document):
    """What a connection implementation generates (IAM, SG rules, env vars, event wiring)."""

    resources: list[dict[str, Any]] = []
    attributes: dict[str, Any] = {}

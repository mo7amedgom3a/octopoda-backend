"""Pydantic models for the curated catalog definitions (YAML under ``definitions/``).

These documents are the **curation overlay** on top of the generated Terraform attribute surface:
they add semantics the provider cannot express (placement, companions, edge rules, icons, UI hints)
and a small overlay on the generated schema (defaults, enums, Octopoda-only fields).

``extra="forbid"`` on purpose: a typo in a definition is a build failure, not a silently ignored
key (definitions/README.md, "Field rules").
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.shared.vocabulary import Intent


class DefinitionDocument(BaseModel):
    """camelCase YAML, snake_case Python, unknown keys rejected."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid", frozen=True)


# --- resource definitions --------------------------------------------------------------------


class Metadata(DefinitionDocument):
    name: str
    version: int = 1
    provider: str
    service: str
    canonical_kind: str
    display_name: str
    description: str | None = None
    icon: str
    scope_level: str = "region"


class ParentRule(DefinitionDocument):
    kind: str
    via: str | None = None
    required: bool = False


class Placement(DefinitionDocument):
    container: bool = False
    allowed_parents: tuple[ParentRule, ...] = Field(default_factory=tuple)


class NetworkChoice(DefinitionDocument):
    """One answer to a placement question, with what it means for the architecture."""

    id: str
    label: str
    effect: str  # the consequence the person accepts by picking it (access, exposure, extra resources)
    recommended: bool = False


class NetworkQuestion(DefinitionDocument):
    """What an agent asks before placing the kind (``tier``, then ``access`` / ``inbound``…)."""

    id: str
    prompt: str
    why: str | None = None
    #: Asked only after an earlier answer, e.g. ``{tier: private}`` for "how will you connect?".
    when: dict[str, str] = Field(default_factory=dict)
    options: tuple[NetworkChoice, ...]


class NetworkProfile(DefinitionDocument):
    """Where the kind lives in a network and how it is reached (agents place and ask from this).

    ``scope``: ``global`` (IAM, CloudFront), ``region`` (S3, SQS, Lambda outside a VPC), ``vpc``
    (subnets, security groups, endpoints) or ``subnet`` (instances, databases, load balancers).
    Derived from the parents and ``scopeLevel`` when absent."""

    scope: Literal["global", "region", "vpc", "subnet"] | None = None
    summary: str | None = None  # where it lives, in one sentence
    reach: str | None = None  # how other services reach it (e.g. a security-group reference)
    questions: tuple[NetworkQuestion, ...] = Field(default_factory=tuple)


class FieldHint(DefinitionDocument):
    label: str | None = None
    widget: str | None = None
    placeholder: str | None = None
    step: int | None = None
    min: int | None = None  # mirrors the YAML/JSON Schema keyword
    max: int | None = None


class Ui(DefinitionDocument):
    shape: Literal["container", "node", "hybrid"] | None = None
    default_size: dict[str, int] | None = None
    color: dict[str, str] | None = None
    field_order: tuple[str, ...] = Field(default_factory=tuple)
    fields: dict[str, FieldHint] = Field(default_factory=dict)


class SchemaOverlay(DefinitionDocument):
    """Overlay applied to the generated JSON Schema (curated wins over provider docs)."""

    defaults: dict[str, Any] = Field(default_factory=dict)
    enums: dict[str, list[Any]] = Field(default_factory=dict)
    extra: dict[str, dict[str, Any]] = Field(default_factory=dict)
    require: tuple[str, ...] = Field(default_factory=tuple)


class Companion(DefinitionDocument):
    kind: str
    handle: str
    required: bool = False
    hidden: bool = True
    config: dict[str, Any] = Field(default_factory=dict)
    when: str | None = None


class ConnectionSide(DefinitionDocument):
    to: str | None = None
    from_: str | None = Field(default=None, alias="from")
    intents: tuple[Intent, ...]
    iam: dict[str, list[str]] = Field(default_factory=dict)
    compiles: tuple[str, ...] = Field(default_factory=tuple)


class Connections(DefinitionDocument):
    outbound: tuple[ConnectionSide, ...] = Field(default_factory=tuple)
    inbound: tuple[ConnectionSide, ...] = Field(default_factory=tuple)


class TerraformSpec(DefinitionDocument):
    resource: str
    template: str | None = None
    import_from: tuple[str, ...] = Field(default_factory=tuple)


class ResourceDefinition(DefinitionDocument):
    api_version: Literal["octopoda.io/v1alpha1"]
    kind: Literal["ResourceDefinition"]
    #: A synthetic kind has no generated provider snapshot: its schema is declared here (free-form
    #: for ``generic``), it is excluded from the "every kind needs a snapshot" check and it is never
    #: rendered back to HCL. See ``definitions/aws/generic.yaml``.
    synthetic: bool = False
    #: Overrides ``catalog.roles`` (which comes from ``catalog/aws/kinds.yaml``, the fetch list);
    #: synthetic kinds are not fetched, so they declare their role here.
    role: Literal["primary", "attachment", "policy", "helper"] | None = None
    metadata: Metadata
    placement: Placement = Field(default_factory=Placement)
    network: NetworkProfile = Field(default_factory=NetworkProfile)
    ui: Ui = Field(default_factory=Ui)
    schema_: SchemaOverlay = Field(default_factory=SchemaOverlay, alias="schema")
    companions: tuple[Companion, ...] = Field(default_factory=tuple)
    connections: Connections = Field(default_factory=Connections)
    terraform: TerraformSpec
    replace_on: tuple[str, ...] = Field(default_factory=tuple)


# --- taxonomy --------------------------------------------------------------------------------


class ProviderSpec(DefinitionDocument):
    id: str
    name: str
    iac_namespaces: tuple[str, ...]
    status: Literal["active", "beta", "planned"] = "active"


class ScopeLevelSpec(DefinitionDocument):
    id: str
    name: str
    depth: int
    parent: str | None = None
    is_billing_boundary: bool = False
    is_location: bool = False


class RegionSpec(DefinitionDocument):
    code: str
    name: str
    geography: str | None = None
    country_code: str | None = None
    zones: tuple[str, ...] = Field(default_factory=tuple)
    sovereign: bool = False


class ProviderCategorySpec(DefinitionDocument):
    slug: str
    name: str
    canonical: str


class ServiceSpec(DefinitionDocument):
    slug: str
    name: str
    category: str
    icon_key: str | None = None
    pricing_code: str | None = None
    docs_url: str | None = None


class Taxonomy(DefinitionDocument):
    provider: ProviderSpec
    scope_levels: tuple[ScopeLevelSpec, ...] = Field(default_factory=tuple)
    regions: tuple[RegionSpec, ...] = Field(default_factory=tuple)
    provider_categories: tuple[ProviderCategorySpec, ...] = Field(default_factory=tuple)
    services: tuple[ServiceSpec, ...] = Field(default_factory=tuple)


class CanonicalCategorySpec(DefinitionDocument):
    id: str
    name: str
    parent: str | None = None
    sort_order: int = 0


class CanonicalKindSpec(DefinitionDocument):
    id: str
    category: str
    name: str
    is_container: bool = False
    description: str | None = None
    icon_key: str | None = None


class CanonicalTaxonomy(DefinitionDocument):
    canonical_categories: tuple[CanonicalCategorySpec, ...] = Field(default_factory=tuple)
    canonical_kinds: tuple[CanonicalKindSpec, ...] = Field(default_factory=tuple)

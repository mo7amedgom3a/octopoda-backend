"""The Terraform generation spec: how the exporter parameterises and packages an architecture.

An agent (or a person) writes this; the deterministic exporter renders every resource from the
graph and applies the spec on top: literal attributes lifted into typed, described variables,
extra outputs, ``default_tags``, a backend, per-environment tfvars, ``.tftest.hcl`` files and a
README. Resource HCL is never part of the spec, so builds stay reproducible.

Keys are snake_case on purpose: they name Terraform things (``use_lockfile``, ``error_message``)
and the agents' skill (``skills/platform/octo-to-terraform``) documents them that way. The API
carries the spec as one opaque document.

Structural rules live here (names, types, sizes); rules that need the graph or the catalog
(a binding points at a real attribute, the type matches its schema) live in
``application/spec_check.py``.
"""

import re
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

#: Terraform and provider constraints the exporter writes when the spec names none.
DEFAULT_TERRAFORM_VERSION = "~> 1.9"
DEFAULT_AWS_VERSION = "~> 6.36"

MAX_VARIABLES = 200
MAX_OUTPUTS = 100
MAX_BINDINGS = 50
MAX_ENVIRONMENTS = 10
MAX_TESTS = 20
MAX_TEST_BYTES = 32_000
MAX_README_BYTES = 64_000
MAX_TAGS = 40

SNAKE_NAME = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
KEBAB_NAME = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
TAG_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9:_./=+@-]{0,127}$")
#: ``~> 1.9``, ``>= 1.6, < 2.0``: Terraform version constraint syntax.
VERSION_CONSTRAINT = re.compile(r"^\s*(?:(?:~>|>=|<=|!=|=|>|<)?\s*\d+(?:\.\d+){0,2}\s*,?\s*)+$")
#: Terraform type expressions the spec accepts (no ``object``/``tuple`` and no ``any``).
TF_TYPE = re.compile(r"^(?:string|number|bool|(?:list|set|map)\((?:string|number|bool)\))$")
#: Attribute path in a component's config: ``instance_class``, ``root_block_device.0.volume_size``.
ATTR_PATH = re.compile(r"^[a-z_][a-z0-9_]*(?:\.(?:\d+|[a-z_][a-z0-9_]*))*$")

#: Names the exporter already declares; a spec variable must not take them (tfvars may set them).
RESERVED_VARIABLES = frozenset({"region"})


class _Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class BackendType(StrEnum):
    NONE = "none"
    S3 = "s3"


class Versions(_Spec):
    terraform: str = DEFAULT_TERRAFORM_VERSION
    aws: str = DEFAULT_AWS_VERSION

    @field_validator("terraform", "aws")
    @classmethod
    def _constraint(cls, value: str) -> str:
        if not VERSION_CONSTRAINT.match(value):
            raise ValueError(f"not a version constraint: {value!r}")
        return value


class Backend(_Spec):
    type: BackendType = BackendType.NONE
    bucket: str | None = None
    key: str | None = None
    region: str | None = None
    use_lockfile: bool = True

    @model_validator(mode="after")
    def _s3_fields(self) -> "Backend":
        if self.type is BackendType.S3 and not (self.bucket and self.key):
            raise ValueError("an s3 backend needs bucket and key")
        if self.type is BackendType.NONE and (self.bucket or self.key):
            raise ValueError("bucket and key are only for an s3 backend")
        return self


class Locals(_Spec):
    """Root ``locals``. ``common_tags`` reach every resource through the provider's ``default_tags``."""

    common_tags: dict[str, str] = Field(default_factory=dict)

    @field_validator("common_tags")
    @classmethod
    def _tags(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > MAX_TAGS:
            raise ValueError(f"at most {MAX_TAGS} common tags")
        for key in value:
            if not TAG_KEY.match(key):
                raise ValueError(f"not a tag key: {key!r}")
            if key.lower().startswith(("aws:", "octopoda:")):
                raise ValueError(f"tag key {key!r} uses a reserved prefix")
        return value


class Binding(_Spec):
    """One attribute of one component (by handle) whose literal value the variable replaces."""

    component: str = Field(min_length=1, max_length=128)
    attr: str = Field(min_length=1, max_length=256)

    @field_validator("attr")
    @classmethod
    def _path(cls, value: str) -> str:
        if not ATTR_PATH.match(value):
            raise ValueError(f"not an attribute path: {value!r}")
        return value


class Validation(_Spec):
    condition: str = Field(min_length=1, max_length=2000)
    error_message: str = Field(min_length=1, max_length=500)

    @field_validator("error_message")
    @classmethod
    def _sentence(cls, value: str) -> str:
        # Terraform requires a sentence: starts uppercase, ends with a period or question mark.
        if not value[0].isupper() or value[-1] not in ".?":
            raise ValueError("error_message is a full sentence (capital first, ending with . or ?)")
        return value


class Variable(_Spec):
    name: str
    type: str = "string"
    description: str = Field(min_length=1, max_length=500)
    default: Any = None
    sensitive: bool = False
    nullable: bool = False
    validation: list[Validation] = Field(default_factory=list, max_length=5)
    binds: list[Binding] = Field(default_factory=list, max_length=MAX_BINDINGS)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not SNAKE_NAME.match(value):
            raise ValueError(f"variable name {value!r} is not snake_case")
        if value in RESERVED_VARIABLES:
            raise ValueError(f"variable name {value!r} is reserved")
        return value

    @field_validator("type")
    @classmethod
    def _type(cls, value: str) -> str:
        compact = value.replace(" ", "")
        if not TF_TYPE.match(compact):
            raise ValueError(f"unsupported variable type {value!r}")
        return compact

    @model_validator(mode="after")
    def _secret_default(self) -> "Variable":
        if self.sensitive and self.default not in (None, ""):
            raise ValueError(f"sensitive variable {self.name!r} must not have a default")
        return self


class Output(_Spec):
    name: str
    description: str = Field(min_length=1, max_length=500)
    component: str = Field(min_length=1, max_length=128)
    attr: str = Field(min_length=1, max_length=256)
    sensitive: bool = False

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not SNAKE_NAME.match(value):
            raise ValueError(f"output name {value!r} is not snake_case")
        return value

    @field_validator("attr")
    @classmethod
    def _path(cls, value: str) -> str:
        if not ATTR_PATH.match(value):
            raise ValueError(f"not an attribute path: {value!r}")
        return value


class SpecEnvironment(_Spec):
    name: str
    tfvars: dict[str, Any] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not KEBAB_NAME.match(value) and not SNAKE_NAME.match(value):
            raise ValueError(f"environment name {value!r} is lowercase (dev, staging, prod)")
        return value


class TestFile(_Spec):
    name: str
    content: str = Field(min_length=1, max_length=MAX_TEST_BYTES)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not SNAKE_NAME.match(value):
            raise ValueError(f"test name {value!r} is snake_case (it becomes tests/<name>.tftest.hcl)")
        return value

    @field_validator("content")
    @classmethod
    def _no_resources(cls, value: str) -> str:
        # Tests assert on the rendered module; they never declare infrastructure of their own.
        if re.search(r'^\s*(resource|data|module|provider)\s+"', value, flags=re.MULTILINE):
            raise ValueError("a test file declares only run, variables and mock_provider blocks")
        return value


class TerraformGenerationSpec(_Spec):
    """See the module docstring. Every field has a default: ``{}`` is a valid (empty) spec."""

    versions: Versions = Field(default_factory=Versions)
    backend: Backend = Field(default_factory=Backend)
    locals: Locals = Field(default_factory=Locals)
    variables: list[Variable] = Field(default_factory=list, max_length=MAX_VARIABLES)
    outputs: list[Output] = Field(default_factory=list, max_length=MAX_OUTPUTS)
    #: component handle → module domain (``network``, ``data``, …), overriding the kind's domain.
    module_overrides: dict[str, str] = Field(default_factory=dict)
    environments: list[SpecEnvironment] = Field(default_factory=list, max_length=MAX_ENVIRONMENTS)
    tests: list[TestFile] = Field(default_factory=list, max_length=MAX_TESTS)
    readme: str | None = Field(default=None, max_length=MAX_README_BYTES)

    @field_validator("module_overrides")
    @classmethod
    def _domains(cls, value: dict[str, str]) -> dict[str, str]:
        for handle, domain in value.items():
            if not SNAKE_NAME.match(domain):
                raise ValueError(f"module for {handle!r} must be a snake_case domain name")
        return value

    @model_validator(mode="after")
    def _unique(self) -> "TerraformGenerationSpec":
        for label, names in (
            ("variable", [v.name for v in self.variables]),
            ("output", [o.name for o in self.outputs]),
            ("environment", [e.name for e in self.environments]),
            ("test", [t.name for t in self.tests]),
        ):
            seen: set[str] = set()
            for name in names:
                if name in seen:
                    raise ValueError(f"duplicate {label} name {name!r}")
                seen.add(name)
        bound: dict[tuple[str, str], str] = {}
        for variable in self.variables:
            for binding in variable.binds:
                key = (binding.component, binding.attr)
                if key in bound:
                    raise ValueError(
                        f"{binding.component}.{binding.attr} is bound by both "
                        f"{bound[key]!r} and {variable.name!r}"
                    )
                bound[key] = variable.name
        declared = {v.name for v in self.variables} | RESERVED_VARIABLES
        for environment in self.environments:
            unknown = sorted(set(environment.tfvars) - declared)
            if unknown:
                raise ValueError(
                    f"environment {environment.name!r} sets undeclared variables: {', '.join(unknown)}"
                )
        return self

    def is_empty(self) -> bool:
        return self == TerraformGenerationSpec()


class PlanStatus(StrEnum):
    """Stale is not a status: a plan is stale while the head's graph revision is past its base
    (computed on read), and an approved plan stays in force until another one is approved."""

    DRAFT = "draft"
    APPROVED = "approved"
    SUPERSEDED = "superseded"


__all__ = [
    "DEFAULT_AWS_VERSION",
    "DEFAULT_TERRAFORM_VERSION",
    "Backend",
    "BackendType",
    "Binding",
    "Locals",
    "Output",
    "PlanStatus",
    "SpecEnvironment",
    "TerraformGenerationSpec",
    "TestFile",
    "Validation",
    "Variable",
    "Versions",
]

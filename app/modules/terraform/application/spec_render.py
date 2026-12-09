"""HCL for the parts of a module a generation spec shapes: declarations and packaging.

Pure and deterministic, like ``layout``: variable and output declarations, ``versions.tf`` with an
optional backend, ``providers.tf`` with ``default_tags``, ``locals.tf``, per-environment tfvars,
test files and the README. Resource blocks are never written here.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.modules.terraform.application import hcl
from app.modules.terraform.domain.generation_spec import (
    DEFAULT_AWS_VERSION,
    DEFAULT_TERRAFORM_VERSION,
    Backend,
    BackendType,
    TerraformGenerationSpec,
    Versions,
)

REGION_DESCRIPTION = "AWS region to deploy to"


class _Required:
    """Sentinel: the variable has no default, so the caller must set it."""

    def __repr__(self) -> str:
        return "REQUIRED"


REQUIRED: Any = _Required()


@dataclass(frozen=True, slots=True)
class RootVariable:
    """A root input. Modules that read ``var.<name>`` declare it too and receive it from the root."""

    name: str
    type: str
    description: str
    default: Any = REQUIRED
    sensitive: bool = False
    nullable: bool | None = None
    validation: tuple[tuple[str, str], ...] = ()

    def block(self, *, in_module: bool = False) -> list[str]:
        body = hcl.Body().attribute("description", self.description).attribute("type", hcl.Raw(self.type))
        if not in_module and self.default is not REQUIRED:
            body.attribute("default", hcl.Raw("null") if self.default is None else self.default)
        if self.sensitive:
            body.attribute("sensitive", True)
        if self.nullable is not None:
            body.attribute("nullable", self.nullable)
        if not in_module:
            for condition, message in self.validation:
                body.block(
                    "validation",
                    hcl.Body().attribute("condition", hcl.Raw(condition)).attribute("error_message", message),
                )
        return hcl.block("variable", body, labels=[self.name])


@dataclass(frozen=True, slots=True)
class ExtraOutput:
    """A spec output: ``attr`` of the resource at ``address`` (as rendered, before the module tree)."""

    name: str
    description: str
    address: str
    attr: str
    sensitive: bool = False


def secret_variable(name: str, path: str) -> RootVariable:
    """A value redacted from the source configuration: typed, described, sensitive, no default."""
    return RootVariable(
        name=name,
        type="string",
        description=f"Sensitive value for {path} (redacted from the source configuration)",
        sensitive=True,
    )


def region_variable() -> RootVariable:
    return RootVariable(name="region", type="string", description=REGION_DESCRIPTION)


def spec_variables(spec: TerraformGenerationSpec) -> list[RootVariable]:
    return [
        RootVariable(
            name=variable.name,
            type=variable.type,
            description=variable.description,
            default=variable.default if "default" in variable.model_fields_set else REQUIRED,
            sensitive=variable.sensitive,
            nullable=variable.nullable or None,
            validation=tuple((rule.condition, rule.error_message) for rule in variable.validation),
        )
        for variable in spec.variables
    ]


def variables_file(variables: Sequence[RootVariable], *, in_module: bool = False) -> str:
    lines: list[str] = []
    for variable in variables:
        lines.extend(variable.block(in_module=in_module))
        lines.append("")
    return hcl.document(lines) if lines else ""


def versions_file(versions: Versions | None = None, backend: Backend | None = None) -> str:
    """``terraform {}``: pessimistic version constraints, plus the backend in the root only."""
    terraform = versions.terraform if versions else DEFAULT_TERRAFORM_VERSION
    aws = versions.aws if versions else DEFAULT_AWS_VERSION
    body = hcl.Body().attribute("required_version", terraform).blank()
    providers = hcl.Body().attribute("aws", {"source": "hashicorp/aws", "version": aws})
    body.block("required_providers", providers)
    if backend is not None and backend.type is BackendType.S3:
        settings = (
            hcl.Body()
            .attribute("bucket", backend.bucket)
            .attribute("key", backend.key)
            .attribute("region", backend.region)
            .attribute("use_lockfile", backend.use_lockfile)
        )
        body.blank().block('backend "s3"', settings)
    return hcl.document(hcl.block("terraform", body))


def providers_file(*, default_tags: bool = False) -> str:
    body = hcl.Body().attribute("region", hcl.Raw("var.region"))
    if default_tags:
        body.blank().block("default_tags", hcl.Body().attribute("tags", hcl.Raw("local.common_tags")))
    return hcl.document(hcl.block("provider", body, labels=["aws"]))


def locals_file(common_tags: Mapping[str, str]) -> str:
    body = hcl.Body().attribute("common_tags", dict(common_tags))
    return hcl.document(hcl.block("locals", body))


def package_files(spec: TerraformGenerationSpec) -> dict[str, str]:
    """Files beside the module: ``env/<name>.tfvars``, ``tests/<name>.tftest.hcl``, README."""
    files: dict[str, str] = {}
    for environment in spec.environments:
        body = hcl.Body()
        for name in sorted(environment.tfvars):
            value = environment.tfvars[name]
            body.attribute(name, hcl.Raw("null") if value is None else value)
        files[f"env/{environment.name}.tfvars"] = hcl.document(body.render())
    for test in spec.tests:
        files[f"tests/{test.name}.tftest.hcl"] = hcl.document(test.content.splitlines())
    if spec.readme:
        files["README.md"] = spec.readme.rstrip() + "\n"
    return files


__all__ = [
    "REQUIRED",
    "ExtraOutput",
    "RootVariable",
    "locals_file",
    "package_files",
    "providers_file",
    "region_variable",
    "secret_variable",
    "spec_variables",
    "variables_file",
    "versions_file",
]

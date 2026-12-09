"""Rendered resource blocks → a root module plus one child module per domain.

The exporter renders every resource as if it lived in one flat module, then this pass places each
block in ``modules/<domain>/main.tf`` and rewires the references that now cross a module boundary:

* ``aws_x.name.attr`` used by another module becomes ``var.x_name_attr`` there, an ``output`` in the
  module that owns the resource, and ``x_name_attr = module.<owner>.x_name_attr`` in the root.
* a bare ``aws_x.name`` in ``depends_on`` (it only orders resources) is dropped from the resource
  and lifted to the module call's ``depends_on``, unless that would make the module graph cyclic.
* ``var.<root input>`` (redacted values, a generation spec's variables) is declared in the module
  and passed through from the root, typed and described as the root declares it.
* a generation spec adds outputs (module output + root output), moves components between modules
  and asks for ``default_tags``; the root alone gets the backend (``root_versions``).

Pure and deterministic: the same blocks give byte-identical files, so ``bundle_hash`` is stable.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field

from app.modules.terraform.application import hcl
from app.modules.terraform.application.spec_render import (
    ExtraOutput,
    RootVariable,
    locals_file,
    providers_file,
    region_variable,
    secret_variable,
    variables_file,
)

LAYOUT_MODULES = "modules"
LAYOUT_FLAT = "flat"
LAYOUTS = frozenset({LAYOUT_MODULES, LAYOUT_FLAT})

CROSS_MODULE_CYCLE = "OCTO_TF_400_MODULE_CYCLE"
UNKNOWN_OUTPUT = "OCTO_TF_400_SPEC_OUTPUT"

#: Kind (without ``aws_``) prefix → domain. First match wins, so longer prefixes come first.
_DOMAIN_PREFIXES: tuple[tuple[str, str], ...] = (
    ("bedrockagentcore", "ai"),
    ("bedrockagent", "ai"),
    ("bedrock", "ai"),
    ("sagemaker", "ai"),
    ("apigatewayv2", "edge"),
    ("api_gateway", "edge"),
    ("cloudfront", "edge"),
    ("route53", "edge"),
    ("acm", "edge"),
    ("lb", "edge"),
    ("alb", "edge"),
    ("wafv2", "security"),
    ("waf", "security"),
    ("iam", "security"),
    ("kms", "security"),
    ("secretsmanager", "security"),
    ("ssm", "security"),
    ("cognito", "security"),
    ("vpc", "network"),
    ("subnet", "network"),
    ("security_group", "network"),
    ("route_table", "network"),
    ("route", "network"),
    ("internet_gateway", "network"),
    ("nat_gateway", "network"),
    ("eip", "network"),
    ("network", "network"),
    ("default_", "network"),
    ("lambda", "compute"),
    ("ecs", "compute"),
    ("ecr", "compute"),
    ("instance", "compute"),
    ("launch_template", "compute"),
    ("autoscaling", "compute"),
    ("sfn", "compute"),
    ("s3", "data"),
    ("dynamodb", "data"),
    ("db_", "data"),
    ("rds", "data"),
    ("elasticache", "data"),
    ("opensearch", "data"),
    ("efs", "data"),
    ("sqs", "messaging"),
    ("sns", "messaging"),
    ("cloudwatch_event", "messaging"),
    ("scheduler", "messaging"),
    ("kinesis", "messaging"),
    ("pipes", "messaging"),
    ("cloudwatch", "observability"),
)

#: The order modules appear in the root ``main.tf`` (unknown domains sort after these).
DOMAIN_ORDER = ("network", "security", "data", "messaging", "compute", "ai", "edge", "observability", "core")

#: Root outputs worth surfacing: kind → (attribute, description).
_ROOT_OUTPUTS: dict[str, tuple[str, str]] = {
    "aws_apigatewayv2_api": ("api_endpoint", "HTTP API endpoint"),
    "aws_api_gateway_rest_api": ("id", "REST API id"),
    "aws_cloudfront_distribution": ("domain_name", "CloudFront domain"),
    "aws_lb": ("dns_name", "Load balancer DNS name"),
    "aws_s3_bucket": ("bucket", "Bucket name"),
    "aws_sqs_queue": ("url", "Queue URL"),
    "aws_sns_topic": ("arn", "Topic ARN"),
    "aws_dynamodb_table": ("name", "Table name"),
    "aws_db_instance": ("address", "Database address"),
    "aws_lambda_function": ("function_name", "Function name"),
}

_ADDRESS = re.compile(r"\b(aws_[a-z0-9_]+)\.([A-Za-z_][A-Za-z0-9_-]*)(?:\.([a-z_][a-z0-9_]*))?")
_VAR = re.compile(r"\bvar\.([A-Za-z_][A-Za-z0-9_]*)")


def domain_of(kind: str) -> str:
    short = kind.removeprefix("aws_")
    for prefix, domain in _DOMAIN_PREFIXES:
        if short.startswith(prefix):
            return domain
    return "core"


def module_address(kind: str, address: str) -> str:
    """The address a resource has once it sits in its domain module."""
    return f"module.{domain_of(kind)}.{address}"


@dataclass(frozen=True, slots=True)
class Block:
    """One top-level resource: its body is rendered here, after cross-module edits."""

    kind: str
    name: str
    body: hcl.Body
    header: str | None = None

    @property
    def address(self) -> str:
        return f"{self.kind}.{self.name}"

    def render(self) -> str:
        lines = hcl.block("resource", self.body, labels=[self.kind, self.name])
        return hcl.document([self.header, *lines] if self.header else lines)


@dataclass
class Layout:
    files: dict[str, str] = field(default_factory=dict)
    #: Resource address as rendered → address in the module tree.
    qualified: dict[str, str] = field(default_factory=dict)
    #: (code, message) for things the layout had to give up on.
    warnings: list[tuple[str, str]] = field(default_factory=list)


def var_name(address: str, attribute: str) -> str:
    kind, name = address.split(".", 1)
    return _ident(f"{kind.removeprefix('aws_')}_{name}_{attribute}")


def assemble(
    blocks: Sequence[Block],
    *,
    sensitive: Mapping[str, str],
    versions: str,
    moved: Sequence[str] = (),
    variables: Sequence[RootVariable] = (),
    outputs: Sequence[ExtraOutput] = (),
    domains: Mapping[str, str] | None = None,
    common_tags: Mapping[str, str] | None = None,
    root_versions: str | None = None,
) -> Layout:
    """Place ``blocks`` in domain modules and write the root module that wires them.

    ``sensitive`` (name → redacted path) and ``variables`` are the root inputs; ``domains`` maps a
    resource address to the module it moves to; ``common_tags`` become ``default_tags``.
    """
    layout = Layout()
    moves = domains or {}
    owner = {block.address: moves.get(block.address) or domain_of(block.kind) for block in blocks}
    kinds = {block.address: block.kind for block in blocks}
    by_domain: dict[str, list[Block]] = {}
    for block in blocks:
        by_domain.setdefault(owner[block.address], []).append(block)
    roots = {name: secret_variable(name, path) for name, path in sensitive.items()}
    roots.update({variable.name: variable for variable in variables})

    module_outputs: dict[str, dict[str, str]] = {}  # producer → {output name: expression}
    inputs: dict[str, dict[str, str]] = {}  # consumer → {variable name: root expression}
    passed: dict[str, set[str]] = {}  # consumer → root inputs it reads
    value_deps: dict[str, set[str]] = {}
    order_deps: dict[str, set[str]] = {}

    for domain in sorted(by_domain):
        texts: list[str] = []
        for block in by_domain[domain]:
            _lift_depends(block.body, domain, owner, order_deps)
            text = _rewire(block.render(), domain, owner, module_outputs, inputs, value_deps)
            for name in _VAR.findall(text):
                if name in roots:
                    passed.setdefault(domain, set()).add(name)
            texts.append(text)
            layout.qualified[block.address] = f"module.{domain}.{block.address}"
        layout.files[f"modules/{domain}/main.tf"] = "\n".join(texts)

    sensitive_outputs: set[str] = set()
    extra = _extra_outputs(outputs, owner, module_outputs, sensitive_outputs, layout.warnings)
    for domain in sorted(by_domain):
        for name, expression in _root_outputs(by_domain[domain]).items():
            module_outputs.setdefault(domain, {})[name] = expression
        layout.files[f"modules/{domain}/versions.tf"] = versions
        declared = _variables(inputs.get(domain, {}), passed.get(domain, set()), roots)
        if declared:
            layout.files[f"modules/{domain}/variables.tf"] = declared
        if module_outputs.get(domain):
            layout.files[f"modules/{domain}/outputs.tf"] = _outputs(module_outputs[domain], sensitive_outputs)

    module_deps = _module_depends(value_deps, order_deps, layout.warnings)
    layout.files["main.tf"] = _root_main(by_domain, inputs, passed, module_deps)
    layout.files["providers.tf"] = providers_file(default_tags=bool(common_tags))
    if common_tags:
        layout.files["locals.tf"] = locals_file(common_tags)
    layout.files["variables.tf"] = variables_file(
        [region_variable(), *(roots[name] for name in sorted(roots))]
    )
    layout.files["versions.tf"] = root_versions or versions
    root_output_file = _root_output_file(blocks, owner, kinds, extra)
    if root_output_file:
        layout.files["outputs.tf"] = root_output_file
    if moved:
        layout.files["moved.tf"] = hcl.document(list(moved))
    layout.files = dict(sorted(layout.files.items()))
    return layout


def _extra_outputs(
    outputs: Sequence[ExtraOutput],
    owner: Mapping[str, str],
    module_outputs: dict[str, dict[str, str]],
    sensitive_outputs: set[str],
    warnings: list[tuple[str, str]],
) -> list[tuple[ExtraOutput, str, str]]:
    """Spec outputs: (output, owning module, module output name); unknown addresses are skipped."""
    placed: list[tuple[ExtraOutput, str, str]] = []
    for output in outputs:
        domain = owner.get(output.address)
        if domain is None:
            warnings.append((UNKNOWN_OUTPUT, f"output {output.name}: {output.address} is not rendered"))
            continue
        name = var_name(output.address, output.attr)
        module_outputs.setdefault(domain, {})[name] = f"{output.address}.{output.attr}"
        if output.sensitive:
            sensitive_outputs.add(name)
        placed.append((output, domain, name))
    return placed


# --- references ---------------------------------------------------------------------------------


def _lift_depends(
    body: hcl.Body, domain: str, owner: Mapping[str, str], order_deps: dict[str, set[str]]
) -> None:
    """Drop ``depends_on`` entries owned by another module; remember them as module ordering."""
    items = body._items  # the layout pass owns these bodies
    for index, (kind, name, value) in enumerate(list(items)):
        if kind != "attr" or name != "depends_on" or not isinstance(value, list):
            continue
        kept = []
        for entry in value:
            expression = entry.expression if isinstance(entry, hcl.Raw) else str(entry)
            producer = owner.get(expression)
            if producer is not None and producer != domain:
                order_deps.setdefault(domain, set()).add(producer)
            else:
                kept.append(entry)
        if kept:
            items[index] = (kind, name, kept)
        else:
            items[index] = ("drop", "", None)
    body._items = [item for item in items if item[0] != "drop"]


def _rewire(  # noqa: PLR0917 - the pass threads its accumulators through
    text: str,
    domain: str,
    owner: Mapping[str, str],
    outputs: dict[str, dict[str, str]],
    inputs: dict[str, dict[str, str]],
    value_deps: dict[str, set[str]],
) -> str:
    def replace(match: re.Match[str]) -> str:
        address = f"{match.group(1)}.{match.group(2)}"
        attribute = match.group(3)
        producer = owner.get(address)
        if producer is None or producer == domain or attribute is None:
            return match.group(0)
        name = var_name(address, attribute)
        outputs.setdefault(producer, {})[name] = f"{address}.{attribute}"
        inputs.setdefault(domain, {})[name] = f"module.{producer}.{name}"
        value_deps.setdefault(domain, set()).add(producer)
        return f"var.{name}"

    return _ADDRESS.sub(replace, text)


def _module_depends(
    value_deps: Mapping[str, set[str]],
    order_deps: Mapping[str, set[str]],
    warnings: list[tuple[str, str]],
) -> dict[str, list[str]]:
    """Ordering-only dependencies become ``depends_on``, unless they would close a cycle."""
    edges: dict[str, set[str]] = {key: set(value) for key, value in value_deps.items()}
    lifted: dict[str, list[str]] = {}
    for consumer in sorted(order_deps):
        for producer in sorted(order_deps[consumer]):
            if producer in edges.get(consumer, set()):
                continue  # a value reference already orders the two modules
            if _reaches(edges, producer, consumer):
                warnings.append(
                    (
                        CROSS_MODULE_CYCLE,
                        f"module.{consumer} must wait for module.{producer}, but that would make the "
                        "module graph cyclic; the explicit depends_on was dropped",
                    )
                )
                continue
            edges.setdefault(consumer, set()).add(producer)
            lifted.setdefault(consumer, []).append(producer)
    return lifted


def _reaches(edges: Mapping[str, set[str]], start: str, goal: str) -> bool:
    seen: set[str] = set()
    stack = [start]
    while stack:
        node = stack.pop()
        if node == goal:
            return True
        if node in seen:
            continue
        seen.add(node)
        stack.extend(edges.get(node, ()))
    return False


# --- files --------------------------------------------------------------------------------------


def _ordered(domains: Iterable[str]) -> list[str]:
    rank = {name: index for index, name in enumerate(DOMAIN_ORDER)}
    return sorted(domains, key=lambda name: (rank.get(name, len(rank)), name))


def _root_main(
    by_domain: Mapping[str, Sequence[Block]],
    inputs: Mapping[str, Mapping[str, str]],
    passed: Mapping[str, set[str]],
    depends: Mapping[str, Sequence[str]],
) -> str:
    lines: list[str] = []
    for domain in _ordered(by_domain):
        count = len(by_domain[domain])
        lines.append(hcl.comment(f"{domain}: {count} resource{'s' if count != 1 else ''}"))
        body = hcl.Body().attribute("source", f"./modules/{domain}")
        wiring = {name: hcl.Raw(expression) for name, expression in inputs.get(domain, {}).items()}
        wiring.update({name: hcl.Raw(f"var.{name}") for name in passed.get(domain, set())})
        if wiring:
            body.blank().attributes(wiring)
        if depends.get(domain):
            body.blank().attribute(
                "depends_on", [hcl.Raw(f"module.{producer}") for producer in _ordered(depends[domain])]
            )
        lines.extend(hcl.block("module", body, labels=[domain]))
        lines.append("")
    return hcl.document(lines)


def _variables(inputs: Mapping[str, str], passed: set[str], roots: Mapping[str, RootVariable]) -> str:
    """A module's inputs: values wired from other modules, then root inputs passed through."""
    lines: list[str] = []
    for name in sorted(inputs):
        producer = inputs[name].split(".")[1]
        body = (
            hcl.Body()
            .attribute("description", f"Wired from module.{producer}")
            .attribute("type", hcl.Raw("any"))
        )
        lines.extend(hcl.block("variable", body, labels=[name]))
        lines.append("")
    for name in sorted(passed):
        lines.extend(roots[name].block(in_module=True))
        lines.append("")
    return hcl.document(lines) if lines else ""


def _outputs(outputs: Mapping[str, str], sensitive: AbstractSet[str] = frozenset()) -> str:
    lines: list[str] = []
    for name in sorted(outputs):
        body = hcl.Body().attribute("description", outputs[name]).attribute("value", hcl.Raw(outputs[name]))
        if name in sensitive:
            body.attribute("sensitive", True)
        lines.extend(hcl.block("output", body, labels=[name]))
        lines.append("")
    return hcl.document(lines)


def _root_outputs(blocks: Sequence[Block]) -> dict[str, str]:
    """Module outputs that back a root output."""
    found: dict[str, str] = {}
    for block in blocks:
        spec = _ROOT_OUTPUTS.get(block.kind)
        if spec is not None:
            found[var_name(block.address, spec[0])] = f"{block.address}.{spec[0]}"
    return found


def _root_output_file(
    blocks: Sequence[Block],
    owner: Mapping[str, str],
    kinds: Mapping[str, str],
    extra: Sequence[tuple[ExtraOutput, str, str]] = (),
) -> str:
    entries: dict[str, hcl.Body] = {}
    for block in sorted(blocks, key=lambda item: item.address):
        spec = _ROOT_OUTPUTS.get(kinds[block.address])
        if spec is None:
            continue
        name = var_name(block.address, spec[0])
        entries[name] = (
            hcl.Body()
            .attribute("description", f"{spec[1]} ({block.address.split('.', 1)[1]})")
            .attribute("value", hcl.Raw(f"module.{owner[block.address]}.{name}"))
        )
    for output, domain, name in extra:
        body = (
            hcl.Body()
            .attribute("description", output.description)
            .attribute("value", hcl.Raw(f"module.{domain}.{name}"))
        )
        if output.sensitive:
            body.attribute("sensitive", True)
        entries[output.name] = body
    lines: list[str] = []
    for name in sorted(entries):
        lines.extend(hcl.block("output", entries[name], labels=[name]))
        lines.append("")
    return hcl.document(lines) if lines else ""


def _ident(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", value)


__all__ = [
    "CROSS_MODULE_CYCLE",
    "LAYOUTS",
    "LAYOUT_FLAT",
    "LAYOUT_MODULES",
    "UNKNOWN_OUTPUT",
    "Block",
    "Layout",
    "assemble",
    "domain_of",
    "module_address",
    "var_name",
]

"""Version snapshot → deterministic HCL module.

The renderer is **schema-driven**: the kind's JSON Schema decides which keys are arguments and which
are blocks (``x-tf-block``), and the graph decides where a value is a reference to another component
instead of a literal. There is no per-kind template, so an attribute the import preserved is never
silently dropped just because a template did not mention it.

Everything here is pure: no I/O, no subprocess, no clock. Validation (``terraform fmt``/``validate``)
is a separate step in the export job.
"""

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import UUID

from app.core.errors import NotFoundError
from app.core.ids import IdPrefix, encode
from app.modules.terraform.application import hcl
from app.modules.terraform.application.hcl import Body, Raw
from app.modules.terraform.application.layout import (
    LAYOUT_MODULES,
    LAYOUTS,
    Block,
    assemble,
    module_address,
)
from app.modules.terraform.application.policy import ERROR_NOT_FOUND
from app.modules.terraform.application.spec_render import (
    ExtraOutput,
    package_files,
    secret_variable,
    spec_variables,
    variables_file,
    versions_file,
)
from app.modules.terraform.domain.generation_spec import TerraformGenerationSpec
from app.modules.terraform.ports.inbound import HclDiagnosticDTO, HclModuleDTO
from app.modules.terraform.ports.outbound import (
    CatalogKinds,
    DraftGraphs,
    EdgeRuleDTO,
    KindRule,
    VersionSnapshot,
    VersionSnapshots,
)

GENERIC_KIND = "generic"
#: Logical containers: they exist on the canvas and in the DSL tree but render no Terraform resource.
GROUP_KINDS = frozenset({"aws_agentcore", "aws_bedrock"})
UNRENDERABLE = "OCTO_TF_400_UNRENDERABLE_KIND"
UNCOMPILED = "OCTO_TF_400_UNCOMPILED_EDGE"
UNKNOWN_ATTRIBUTE = "OCTO_TF_400_UNKNOWN_ATTRIBUTE"
MISSING_PARENT = "OCTO_TF_400_MISSING_PARENT"
MISSING_ATTRIBUTE = "OCTO_TF_400_MISSING_ATTRIBUTE"
SPEC_BINDING = "OCTO_TF_400_SPEC_BINDING"

#: Companion kind → (owner attribute, referenced attribute of the companion).
_COMPANION_ATTRIBUTE: dict[str, tuple[str, str]] = {
    "aws_iam_role": ("role", "arn"),
    "aws_db_subnet_group": ("db_subnet_group_name", "name"),
    "aws_db_parameter_group": ("parameter_group_name", "name"),
    "aws_iam_instance_profile": ("iam_instance_profile", "name"),
}

#: Owners whose IAM role companion is not called ``role``.
_COMPANION_ATTRIBUTE_BY_OWNER: dict[str, tuple[str, str]] = {
    "aws_ecs_task_definition": ("execution_role_arn", "arn"),
    "aws_bedrockagent_agent": ("agent_resource_role_arn", "arn"),
    "aws_bedrockagent_knowledge_base": ("role_arn", "arn"),
    "aws_bedrockagentcore_agent_runtime": ("role_arn", "arn"),
    "aws_bedrockagentcore_gateway": ("role_arn", "arn"),
    # An instance profile names its role (not its ARN).
    "aws_iam_instance_profile": ("role", "name"),
}

#: Owner kind → where its security groups live.
_SECURITY_GROUP_ATTRIBUTE: dict[str, str] = {
    "aws_lambda_function": "vpc_config.security_group_ids",
    "aws_db_instance": "vpc_security_group_ids",
    "aws_rds_cluster": "vpc_security_group_ids",
    "aws_lb": "security_groups",
    "aws_instance": "vpc_security_group_ids",
    "aws_ecs_service": "network_configuration.security_groups",
    "aws_ec2_instance_connect_endpoint": "security_group_ids",
    "aws_vpc_endpoint": "security_group_ids",
}

#: Edge compile kinds this renderer implements; the rest produce a warning diagnostic.
_COMPILED = frozenset(
    {
        "env_ref",
        "iam_statement",
        "sg_attachment",
        "event_source_mapping",
        "route_gateway",
        "route_association_subnet",
        "http_api_integration",
        "lambda_permission",
        "sns_subscription",
        "dynamodb_stream",
        "event_target",
        "cdn_origin",
        "dns_alias",
        "acm_attachment",
        "ecs_network_subnet",
        "ecs_security_group",
        "ecs_load_balancer",
        "lb_subnet",
        "db_subnet_group_subnet",
        "listener_target_group",
        "gateway_target_lambda",
        "agent_guardrail",
        "kb_data_source",
        "agentcore_artifact",
        "knowledge_base_storage",
    }
)

#: Attributes that point at another component when authored as a handle (the agent writes these).
_REFERENCE_COMPONENT: dict[str, tuple[str, str]] = {
    "role": ("aws_iam_role", "arn"),
    "db_subnet_group_name": ("aws_db_subnet_group", "name"),
    "parameter_group_name": ("aws_db_parameter_group", "name"),
    "task_definition": ("aws_ecs_task_definition", "arn"),
    "allocation_id": ("aws_eip", "id"),
    "kms_key_id": ("aws_kms_key", "arn"),
    # A security-group reference: "allow the app's group", never a CIDR inside the VPC.
    "source_security_group_id": ("aws_security_group", "id"),
    "iam_instance_profile": ("aws_iam_instance_profile", "name"),
    "customer_encryption_key_arn": ("aws_kms_key", "arn"),
}

#: Where one kind's reference attribute points elsewhere than the default above.
_REFERENCE_BY_OWNER: dict[tuple[str, str], tuple[str, str]] = {
    ("aws_iam_instance_profile", "role"): ("aws_iam_role", "name"),  # a profile names its role
}

#: What a Lambda needs to consume an SQS queue when the edge carries no explicit actions.
_SQS_TRIGGER_ACTIONS = frozenset({"sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"})

#: What a Lambda needs to consume a DynamoDB stream when the edge carries no explicit actions.
_DYNAMODB_STREAM_ACTIONS = frozenset(
    {
        "dynamodb:DescribeStream",
        "dynamodb:GetRecords",
        "dynamodb:GetShardIterator",
        "dynamodb:ListStreams",
    }
)

_ARN_LEAVES = {"load_balancer_arn", "certificate_arn", "target_group_arn", "role_arn"}
_NAME_LEAVES = {"db_subnet_group_name", "parameter_group_name"}
_MULTI_LEAVES = {"subnets", "subnet_ids"}

#: What a component exposes when another one references it (queue URL, bucket id, ...).
_REFERENCE_ATTRIBUTE: dict[str, str] = {
    "aws_sqs_queue": "url",
    "aws_db_instance": "address",
    "aws_lb_target_group": "arn",
    "aws_lb": "arn",
    "aws_rds_cluster": "endpoint",
    "aws_iam_role": "arn",
}

_SLUG = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True, slots=True)
class _Component:
    id: UUID
    handle: str
    kind: str
    overrides: dict[str, Any]
    tags: dict[str, str]
    parent_id: UUID | None
    owned_by_id: UUID | None
    extensions: dict[str, Any]

    @property
    def address(self) -> str:
        return f"{self.kind}.{self.handle}"


@dataclass(frozen=True, slots=True)
class _Edge:
    from_id: UUID
    to_id: UUID
    intent: str
    actions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Extra:
    """A resource that is not a component: today an SQS → Lambda event source mapping."""

    kind: str
    name: str
    body: Body
    comment: str = ""


@dataclass
class _Rendered:
    files: dict[str, str] = field(default_factory=dict)
    diagnostics: list[HclDiagnosticDTO] = field(default_factory=list)
    variables: dict[str, str] = field(default_factory=dict)
    iam: dict[UUID, set[str]] = field(default_factory=dict)
    addresses: dict[str, UUID] = field(default_factory=dict)
    extras: list[_Extra] = field(default_factory=list)
    #: Every resource in render order; the module layout places these, the flat one ignores them.
    blocks: list[Block] = field(default_factory=list)
    components: int = 0

    def warn(self, code: str, message: str, *, address: str | None = None) -> None:
        self.diagnostics.append(
            HclDiagnosticDTO(level="warning", code=code, message=message, address=address)
        )


def owned_by_folder(snapshot: VersionSnapshot, folder: str) -> VersionSnapshot:
    """The snapshot without components another Terraform root defines (and their connections).

    A component is someone else's when a ``terraform`` source ref places it in a root other than
    ``folder`` (a ref without a root predates the two-way sync and came from the bound root)."""
    target = folder.strip().strip("/") or "."

    def foreign(document: Mapping[str, Any]) -> bool:
        return any(
            isinstance(ref, Mapping)
            and ref.get("type") == "terraform"
            and ref.get("address")
            and (str(ref.get("root") or "").strip().strip("/") or None) != target
            for ref in document.get("sourceRefs") or []
        )

    dropped = {item.subject_id for item in snapshot.components if foreign(item.document)}
    if not dropped:
        return snapshot
    return replace(
        snapshot,
        components=[item for item in snapshot.components if item.subject_id not in dropped],
        connections=[
            item
            for item in snapshot.connections
            if str(item.document.get("fromId")) not in {str(x) for x in dropped}
            and str(item.document.get("toId")) not in {str(x) for x in dropped}
        ],
    )


class TerraformExporter:
    """``TerraformPort`` (+ ``DraftRenderPort``): render a version or a draft, no side effects."""

    def __init__(
        self,
        snapshots: VersionSnapshots,
        kinds: CatalogKinds,
        drafts: DraftGraphs | None = None,
        *,
        layout: str = LAYOUT_MODULES,
    ) -> None:
        if layout not in LAYOUTS:
            raise ValueError(f"unknown Terraform layout: {layout}")
        self._snapshots = snapshots
        self._kinds = kinds
        self._drafts = drafts
        self._layout = layout

    async def render(
        self,
        org_id: UUID,
        architecture_id: UUID,
        version_id: UUID,
        *,
        target: str = "terraform",
        layout: str | None = None,
        spec: TerraformGenerationSpec | None = None,
        managed_root: str | None = None,
    ) -> HclModuleDTO | None:
        """``managed_root``: render only what that folder owns (git's two-way sync) — components
        imported from another Terraform root are that code's, and are left out. ``None`` when
        nothing is left."""
        if target not in {"terraform", "opentofu"}:
            return None
        snapshot = await self._snapshots.snapshot(org_id, architecture_id, version_id)
        if snapshot is None:
            raise NotFoundError("Version not found", code=ERROR_NOT_FOUND)
        if managed_root is not None:
            snapshot = owned_by_folder(snapshot, managed_root)
            if not snapshot.components:
                return None
        return await self._render_snapshot(org_id, snapshot, layout or self._layout, spec)

    async def render_draft(
        self,
        org_id: UUID,
        architecture_id: UUID,
        proposal_id: UUID | None = None,
        *,
        layout: str | None = None,
        ops: Sequence[dict[str, Any]] | None = None,
        spec: TerraformGenerationSpec | None = None,
    ) -> HclModuleDTO | None:
        """``DraftRenderPort``: the live head, a proposal's resulting graph, or the graph ``ops``
        would produce on the head (an agent's draft before it is proposed). No ``moved``."""
        if self._drafts is None:
            return None
        if ops is not None:
            snapshot = await self._drafts.ops(org_id, architecture_id, ops)
        elif proposal_id is None:
            snapshot = await self._drafts.head(org_id, architecture_id)
        else:
            snapshot = await self._drafts.proposal(org_id, proposal_id)
        if snapshot is None or snapshot.architecture_id != architecture_id:
            return None
        return await self._render_snapshot(org_id, snapshot, layout or self._layout, spec)

    async def _render_snapshot(
        self,
        org_id: UUID,
        snapshot: VersionSnapshot,
        layout: str = LAYOUT_MODULES,
        spec: TerraformGenerationSpec | None = None,
    ) -> HclModuleDTO:
        if layout not in LAYOUTS:
            raise ValueError(f"unknown Terraform layout: {layout}")
        spec = spec or TerraformGenerationSpec()
        components, edges = _graph(snapshot)
        rules = await self._kinds.many({component.kind for component in components.values()})
        rendered = _render(components, edges, rules, binds=_bindings(spec, components))
        modular = layout == LAYOUT_MODULES
        moved = await self._moved(org_id, snapshot, components, rules, modular=modular)
        addresses = dict(rendered.addresses)
        by_handle = {component.handle: component for component in components.values()}
        outputs = _spec_outputs(spec, by_handle, rendered)
        if modular:
            tree = assemble(
                rendered.blocks,
                sensitive=rendered.variables,
                versions=versions_file(spec.versions),
                root_versions=versions_file(spec.versions, spec.backend),
                moved=moved,
                variables=spec_variables(spec),
                outputs=outputs,
                domains={
                    by_handle[handle].address: domain
                    for handle, domain in spec.module_overrides.items()
                    if handle in by_handle
                },
                common_tags=spec.locals.common_tags,
            )
            files = tree.files
            for code, message in tree.warnings:
                rendered.warn(code, message)
            addresses = {tree.qualified.get(address, address): cid for address, cid in addresses.items()}
            _relocate_diagnostics(rendered, tree.qualified)
        else:
            if moved:
                rendered.files["moved.tf"] = hcl.document(moved)
            rendered.files["versions.tf"] = versions_file(spec.versions, spec.backend)
            declared = [
                *(secret_variable(name, path) for name, path in sorted(rendered.variables.items())),
                *spec_variables(spec),
            ]
            if declared:
                rendered.files["variables.tf"] = variables_file(declared)
            if outputs:
                rendered.files["outputs.tf"] = _flat_outputs(outputs)
            files = {path: content for path, content in sorted(rendered.files.items())}
        files = dict(sorted({**files, **package_files(spec)}.items()))
        diagnostics = sorted(
            rendered.diagnostics, key=lambda item: (item.code, item.address or "", item.message)
        )
        return HclModuleDTO(
            version_id=snapshot.version_id,
            seq=snapshot.seq,
            files=files,
            bundle_hash=_bundle_hash(files),
            components=rendered.components,
            diagnostics=diagnostics,
            addresses=addresses,
            graph_revision=snapshot.graph_revision,
        )

    async def _moved(
        self,
        org_id: UUID,
        snapshot: VersionSnapshot,
        current: Mapping[UUID, _Component],
        rules: Mapping[str, KindRule | None],
        *,
        modular: bool = False,
    ) -> list[str]:
        """Emit ``moved`` for a component whose address changed and whose identity did not."""
        parent_id = snapshot.parent_version_id
        if parent_id is None:
            return []
        parent = await self._snapshots.snapshot(org_id, snapshot.architecture_id, parent_id)
        if parent is None:
            return []
        previous, _ = _graph(parent)
        lines: list[str] = []
        for subject_id in sorted(current, key=str):
            before = previous.get(subject_id)
            after = current[subject_id]
            if before is None or GENERIC_KIND in {before.kind, after.kind}:
                continue
            if before.address == after.address or after.kind not in rules:
                continue
            source, target = before.address, after.address
            if modular:
                source = module_address(before.kind, source)
                target = module_address(after.kind, target)
            lines.extend(
                hcl.block("moved", Body().attribute("from", Raw(source)).attribute("to", Raw(target)))
            )
            lines.append("")
        return lines


# --- graph --------------------------------------------------------------------------------------


def _graph(snapshot: VersionSnapshot) -> tuple[dict[UUID, _Component], list[_Edge]]:
    components: dict[UUID, _Component] = {}
    for document in snapshot.components:
        body = document.document
        handle = body.get("handle")
        kind = body.get("kind")
        if not isinstance(handle, str) or not isinstance(kind, str):
            continue
        components[document.subject_id] = _Component(
            id=document.subject_id,
            handle=handle,
            kind=kind,
            overrides=dict(body.get("overrides") or {}),
            tags={str(key): str(value) for key, value in (body.get("tags") or {}).items()},
            parent_id=_uuid(body.get("parentId")),
            owned_by_id=_uuid(body.get("ownedById")),
            extensions=dict(body.get("extensions") or {}),
        )
    edges: list[_Edge] = []
    for document in snapshot.connections:
        body = document.document
        from_id, to_id = _uuid(body.get("fromId")), _uuid(body.get("toId"))
        intent = body.get("intent")
        if from_id is None or to_id is None or not isinstance(intent, str):
            continue
        edges.append(
            _Edge(
                from_id=from_id,
                to_id=to_id,
                intent=intent,
                actions=tuple(str(action) for action in (body.get("actions") or ())),
            )
        )
    return components, edges


# --- rendering ----------------------------------------------------------------------------------


def _render(
    components: Mapping[UUID, _Component],
    edges: Sequence[_Edge],
    rules: Mapping[str, KindRule | None],
    *,
    binds: Mapping[UUID, Sequence[tuple[str, str]]] | None = None,
) -> _Rendered:
    rendered = _Rendered()
    for component in components.values():
        if component.kind == GENERIC_KIND:
            rendered.warn(
                UNRENDERABLE,
                f"{component.handle}: generic component ({_terraform_type(component)}) has no "
                "Terraform kind and is not rendered",
                address=component.address,
            )
    renderable = {
        component_id: component
        for component_id, component in components.items()
        if component.kind != GENERIC_KIND
    }
    for component_id in _topological_order(renderable):
        component = renderable[component_id]
        if component.kind in GROUP_KINDS:
            continue
        rule = rules.get(component.kind)
        if rule is None:
            rendered.warn(
                UNRENDERABLE, f"{component.handle}: catalog kind is missing", address=component.address
            )
            continue
        body = _component_body(
            component, components, rule, rules, edges, rendered, (binds or {}).get(component_id, ())
        )
        _emit(rendered, component, body)
    for extra in rendered.extras:
        _emit_extra(rendered, extra)
    _emit_iam(rendered, renderable)
    return rendered


def _component_body(  # noqa: PLR0917 - a renderer helper takes the context it reads
    component: _Component,
    components: Mapping[UUID, _Component],
    rule: KindRule,
    rules: Mapping[str, KindRule | None],
    edges: Sequence[_Edge],
    rendered: _Rendered,
    binds: Sequence[tuple[str, str]] = (),
) -> Body:
    config = _component_config(component, components, rule, rules, edges, rendered, binds)
    return _body(config, _properties(rule))


def _component_config(  # noqa: PLR0912, PLR0915, PLR0917 - a renderer helper takes the context it reads
    component: _Component,
    components: Mapping[UUID, _Component],
    rule: KindRule,
    rules: Mapping[str, KindRule | None],
    edges: Sequence[_Edge],
    rendered: _Rendered,
    binds: Sequence[tuple[str, str]] = (),
) -> dict[str, Any]:
    """The resource's arguments, references included (``Raw``), before they become HCL."""
    properties = _properties(rule)
    config = _effective_config(component, rule, properties, rendered)
    if component.kind == "aws_apigatewayv2_api":
        config.setdefault("name", component.handle)
        config.setdefault("protocol_type", "HTTP")
    if component.kind == "aws_dynamodb_table":
        config.setdefault("billing_mode", "PAY_PER_REQUEST")
        _ensure_dynamodb_attributes(config)
    if component.kind == "aws_cloudwatch_event_bus":
        config.setdefault("name", component.handle)
    if component.kind == "aws_cloudwatch_event_rule":
        config.setdefault("name", component.handle)
        config.setdefault("event_pattern", '{"source": ["octopoda"]}')
    if component.kind == "aws_cloudfront_distribution":
        config.setdefault("enabled", True)
        config.setdefault("is_ipv6_enabled", True)
        config.setdefault("price_class", "PriceClass_100")
    if component.kind == "aws_route53_record":
        config.setdefault("type", "A")
    if component.kind == "aws_acm_certificate":
        config.setdefault("validation_method", "DNS")
    if component.kind == "aws_ecr_repository":
        config.setdefault("name", component.handle)
    if component.kind == "aws_ecs_cluster":
        config.setdefault("name", component.handle)
    if component.kind == "aws_ecs_task_definition":
        config.setdefault("family", component.handle)
        config.setdefault("network_mode", "awsvpc")
        config.setdefault("requires_compatibilities", ["FARGATE"])
        config.setdefault("cpu", "256")
        config.setdefault("memory", "512")
    if component.kind == "aws_ecs_service":
        config.setdefault("name", component.handle)
        config.setdefault("launch_type", "FARGATE")
        config.setdefault("desired_count", 1)
    if component.kind == "aws_kms_alias":
        config.setdefault("name", f"alias/{_slug(component.handle)}")
    if component.kind in {
        "aws_bedrockagentcore_agent_runtime",
        "aws_bedrockagentcore_browser",
        "aws_bedrockagentcore_code_interpreter",
    }:
        config.setdefault("network_configuration", [{"network_mode": "PUBLIC"}])
    _apply_s3_defaults(component, components, config)
    _apply_parent(component, components, rule, properties, config, rendered)
    _apply_companions(component, components, properties, config, rendered)
    if component.kind == "aws_lambda_function" and _role_of(component, components) is None:
        rendered.warn(
            MISSING_ATTRIBUTE,
            f"{component.handle}: no execution role (add an iam-role companion)",
            address=component.address,
        )
    if component.kind == "aws_lambda_function" and not ({"filename", "s3_bucket", "image_uri"} & set(config)):
        # `terraform validate` requires one of these for a Zip function. The artifact is supplied
        # at deploy time; the convention is `<handle>.zip` in the module directory.
        config["filename"] = f"{_slug(component.handle)}.zip"
    _resolve_references(component, components, config)
    _apply_binds(component, properties, config, binds, rendered)
    _apply_redacted(component, properties, config, rendered)
    _apply_edges(component, components, rule, properties, config, edges, rendered)
    _apply_tags(component, properties, config)
    return config


def _apply_s3_defaults(
    component: _Component, components: Mapping[UUID, _Component], config: dict[str, Any]
) -> None:
    """S3 companions: a website needs a document; a policy waits for the bucket's access block."""
    if component.kind == "aws_s3_bucket_website_configuration" and not (
        {"index_document", "redirect_all_requests_to"} & set(config)
    ):
        config["index_document"] = [{"suffix": "index.html"}]
    if component.kind == "aws_s3_bucket_policy" and component.parent_id is not None:
        # AWS rejects a public policy while the bucket's public access block is still applied.
        blocks = sorted(
            item.address
            for item in components.values()
            if item.kind == "aws_s3_bucket_public_access_block" and item.parent_id == component.parent_id
        )
        if blocks:
            depends = config.setdefault("depends_on", [])
            if isinstance(depends, list):
                depends.extend(Raw(address) for address in blocks)


def _effective_config(
    component: _Component,
    rule: KindRule,
    properties: Mapping[str, Any],
    rendered: _Rendered,
) -> dict[str, Any]:
    """Only authored values: catalog defaults are Terraform's job (`defaults` stay in the catalog).

    Emitting them would make every export a wall of provider defaults and would defeat the
    "export is the diff against nothing" review experience.
    """
    config: dict[str, Any] = {}
    for key, value in component.overrides.items():
        if properties and key not in properties:
            rendered.warn(
                UNKNOWN_ATTRIBUTE,
                f"{component.handle}: {key} is not an argument of {component.kind}",
                address=component.address,
            )
            continue
        config[key] = _deep(value)
    return config


def _apply_parent(  # noqa: PLR0917 - a renderer helper takes the context it reads
    component: _Component,
    components: Mapping[UUID, _Component],
    rule: KindRule,
    properties: Mapping[str, Any],
    config: dict[str, Any],
    rendered: _Rendered,
) -> None:
    if component.parent_id is None:
        return
    parent = components.get(component.parent_id)
    if parent is None:
        rendered.warn(MISSING_PARENT, f"{component.handle}: parent is missing", address=component.address)
        return
    via = next((item.via for item in rule.parents if item.kind == parent.kind), None)
    if not via:
        return
    _set_path(config, properties, via, _parent_reference(via, parent.address))


def _apply_companions(
    component: _Component,
    components: Mapping[UUID, _Component],
    properties: Mapping[str, Any],
    config: dict[str, Any],
    rendered: _Rendered,
) -> None:
    for candidate in components.values():
        if candidate.owned_by_id != component.id or candidate.id == component.id:
            continue
        mapping = None
        if candidate.kind == "aws_iam_role":
            mapping = _COMPANION_ATTRIBUTE_BY_OWNER.get(component.kind)
        mapping = mapping or _COMPANION_ATTRIBUTE.get(candidate.kind)
        if mapping is not None:
            attribute, target = mapping
            if not properties or attribute in properties:
                config[attribute] = Raw(f"{candidate.address}.{target}")
            continue
        if candidate.kind == "aws_security_group":
            path = _SECURITY_GROUP_ATTRIBUTE.get(component.kind)
            if path:
                _append_path(config, properties, path, Raw(f"{candidate.address}.id"))
            continue
        if candidate.parent_id == component.id:
            # A child companion (a VPC's gateway, a load balancer's listener) references its owner
            # already; making the owner wait for it as well would be a cycle.
            continue
        # A companion without an argument link still has to exist before its owner.
        depends = config.setdefault("depends_on", [])
        if isinstance(depends, list):
            depends.append(Raw(candidate.address))


@dataclass(frozen=True, slots=True)
class RenderedComponent:
    """What ``spec_check`` needs to know about one component as the exporter renders it."""

    handle: str
    kind: str
    address: str
    rule: KindRule
    config: dict[str, Any]
    redacted: tuple[str, ...]


async def component_configs(snapshot: VersionSnapshot, kinds: CatalogKinds) -> dict[str, RenderedComponent]:
    """handle → the component's arguments as rendered without a spec (references are ``Raw``)."""
    components, edges = _graph(snapshot)
    rules = await kinds.many({component.kind for component in components.values()})
    scratch = _Rendered()
    found: dict[str, RenderedComponent] = {}
    for component in components.values():
        rule = rules.get(component.kind)
        if component.kind == GENERIC_KIND or component.kind in GROUP_KINDS or rule is None:
            continue
        config = _component_config(component, components, rule, rules, edges, scratch)
        found[component.handle] = RenderedComponent(
            handle=component.handle,
            kind=component.kind,
            address=component.address,
            rule=rule,
            config=config,
            redacted=tuple(_redacted_paths(component)),
        )
    return found


def _apply_binds(
    component: _Component,
    properties: Mapping[str, Any],
    config: dict[str, Any],
    binds: Sequence[tuple[str, str]],
    rendered: _Rendered,
) -> None:
    """A generation spec's variables replace the literal values they bind.

    Runs after references are resolved and before redaction and edges, so a value the graph wires
    (a parent id, an edge's target) always wins over a binding; ``spec_check`` rejects those.
    """
    for path, name in binds:
        parts = path.split(".")
        if any(part.isdigit() and part != "0" for part in parts):
            rendered.warn(
                SPEC_BINDING,
                f"{component.handle}: {path} binds a list item other than the first",
                address=component.address,
            )
            continue
        _set_path(
            config, properties, ".".join(part for part in parts if not part.isdigit()), Raw(f"var.{name}")
        )


def _bindings(
    spec: TerraformGenerationSpec, components: Mapping[UUID, _Component]
) -> dict[UUID, list[tuple[str, str]]]:
    """Component id → [(attribute path, variable name)] from the spec's ``binds``."""
    by_handle = {component.handle: component.id for component in components.values()}
    binds: dict[UUID, list[tuple[str, str]]] = {}
    for variable in spec.variables:
        for binding in variable.binds:
            component_id = by_handle.get(binding.component)
            if component_id is not None:
                binds.setdefault(component_id, []).append((binding.attr, variable.name))
    return binds


def _spec_outputs(
    spec: TerraformGenerationSpec, by_handle: Mapping[str, _Component], rendered: _Rendered
) -> list[ExtraOutput]:
    outputs: list[ExtraOutput] = []
    for output in spec.outputs:
        component = by_handle.get(output.component)
        if component is None or component.address not in rendered.addresses:
            rendered.warn(SPEC_BINDING, f"output {output.name}: {output.component} is not rendered")
            continue
        outputs.append(
            ExtraOutput(
                name=output.name,
                description=output.description,
                address=component.address,
                attr=output.attr,
                sensitive=output.sensitive,
            )
        )
    return outputs


def _flat_outputs(outputs: Sequence[ExtraOutput]) -> str:
    lines: list[str] = []
    for output in sorted(outputs, key=lambda item: item.name):
        body = (
            hcl.Body()
            .attribute("description", output.description)
            .attribute("value", Raw(f"{output.address}.{output.attr}"))
        )
        if output.sensitive:
            body.attribute("sensitive", True)
        lines.extend(hcl.block("output", body, labels=[output.name]))
        lines.append("")
    return hcl.document(lines)


def _apply_redacted(
    component: _Component,
    properties: Mapping[str, Any],
    config: dict[str, Any],
    rendered: _Rendered,
) -> None:
    for path in _redacted_paths(component):
        name = _variable_name(component, path)
        rendered.variables[name] = path
        _set_path(config, properties, path, Raw(f"var.{name}"))


def _apply_edges(  # noqa: PLR0917, PLR0912, PLR0915 - one branch per compile kind
    component: _Component,
    components: Mapping[UUID, _Component],
    rule: KindRule,
    properties: Mapping[str, Any],
    config: dict[str, Any],
    edges: Sequence[_Edge],
    rendered: _Rendered,
) -> None:
    for edge in edges:
        if edge.from_id != component.id:
            continue
        target = components.get(edge.to_id)
        if target is None or target.kind == GENERIC_KIND:
            continue
        allowed = _edge_rule(rule, target.kind, edge.intent)
        if allowed is None:
            continue
        # `compiles` lists everything the edge means, not alternatives: a lambda → S3 edge is an
        # environment variable *and* an IAM policy; a queue trigger is a resource *and* a policy.
        compiles = set(allowed.compiles)
        actions = edge.actions or allowed.actions
        applied = False
        if "env_ref" in compiles:
            _compile_env_ref(target, config)
            applied = True
        if "sg_attachment" in compiles:
            path = _SECURITY_GROUP_ATTRIBUTE.get(component.kind)
            if path:
                _append_path(config, properties, path, Raw(f"{target.address}.id"))
                applied = True
        if "event_source_mapping" in compiles:
            _compile_event_source_mapping(component, target, components, actions, rendered)
            applied = True
        if "route_gateway" in compiles:
            _compile_route_gateway(target, config)
            applied = True
        if "route_association_subnet" in compiles:
            config["subnet_id"] = Raw(f"{target.address}.id")
            applied = True
        if "http_api_integration" in compiles:
            _compile_http_api(component, target, rendered)
            applied = True
        if "sns_subscription" in compiles:
            _compile_sns_subscription(component, target, rendered)
            applied = True
        if "dynamodb_stream" in compiles:
            config["stream_enabled"] = True
            config["stream_view_type"] = "NEW_AND_OLD_IMAGES"
            _compile_dynamodb_stream(component, target, components, actions, rendered)
            applied = True
        if "event_target" in compiles:
            _compile_event_target(component, target, rendered)
            applied = True
        if "cdn_origin" in compiles:
            _compile_cdn_origin(component, target, config, rendered)
            applied = True
        if "dns_alias" in compiles:
            _compile_dns_alias(component, target, config)
            applied = True
        if "acm_attachment" in compiles:
            _compile_acm_attachment(component, target, config)
            applied = True
        if "ecs_network_subnet" in compiles:
            _compile_ecs_subnet(target, config)
            applied = True
        if "ecs_security_group" in compiles:
            _compile_ecs_security_group(target, config)
            applied = True
        if "ecs_load_balancer" in compiles:
            _compile_ecs_load_balancer(component, target, config)
            applied = True
        if "lb_subnet" in compiles:
            _compile_lb_subnet(target, config, properties)
            applied = True
        if "db_subnet_group_subnet" in compiles:
            _compile_db_subnet_group_subnet(target, config, properties)
            applied = True
        if "listener_target_group" in compiles:
            _compile_listener_target_group(target, config)
            applied = True
        if "gateway_target_lambda" in compiles:
            _compile_gateway_target_lambda(target, config)
            applied = True
        if "agent_guardrail" in compiles:
            _compile_agent_guardrail(target, config)
            applied = True
        if "kb_data_source" in compiles:
            _compile_kb_data_source(target, config)
            applied = True
        if "agentcore_artifact" in compiles:
            _compile_agentcore_artifact(target, config)
            applied = True
        if "knowledge_base_storage" in compiles:
            _compile_knowledge_base_storage(component, target, components, config)
            applied = True
        if "iam_statement" in compiles:
            role = _role_of(component, components)
            if role is None and target.kind == "aws_lambda_function":
                # A queue's `triggers` edge grants the receiving Lambda permission to poll.
                role = _role_of(target, components)
            if role is None:
                rendered.warn(
                    UNCOMPILED,
                    f"{component.handle} → {target.address}: no IAM role to attach {edge.intent}",
                    address=component.address,
                )
            else:
                rendered.iam.setdefault(role.id, set()).update(actions)
                applied = True
        if not applied:
            rendered.warn(
                UNCOMPILED,
                f"{component.handle} → {target.address} ({edge.intent}): no compiler for "
                f"{', '.join(allowed.compiles) or 'this edge'}",
                address=component.address,
            )


def _apply_tags(component: _Component, properties: Mapping[str, Any], config: dict[str, Any]) -> None:
    if properties and "tags" not in properties:
        return
    tags = dict(component.tags)
    tags.setdefault("octopoda:managed", "true")
    tags.setdefault("octopoda:component", encode(IdPrefix.COMPONENT, component.id))
    config["tags"] = tags


def _body(config: Mapping[str, Any], properties: Mapping[str, Any]) -> Body:
    body = Body()
    for key in sorted(config):
        prop = properties.get(key) or {}
        if (prop.get("x-octopoda") or {}).get("synthetic"):
            continue
        marker = prop.get("x-tf-block")
        value = config[key]
        if isinstance(marker, str):
            _emit_block(body, key, marker, prop, value)
        elif key == "depends_on" and isinstance(value, list):
            body.attribute(key, value)
        else:
            body.attribute(key, value)
    return body


def _emit_block(body: Body, name: str, marker: str, schema: Mapping[str, Any], value: Any) -> None:
    """Render a nested block from the schema, recursively.

    ``x-tf-block`` is on every nested level of the generated schema (for example
    `server_side_encryption_configuration → rule → apply_server_side_encryption_by_default`).
    Rendering a nested block as an attribute (`rule = [{...}]`) is invalid HCL.
    """
    nested = _block_properties(schema)
    if marker == "map":
        items = value.values() if isinstance(value, dict) else []
    elif marker in {"list", "set", "single"}:
        items = [value] if isinstance(value, dict) else (value if isinstance(value, list) else [])
    else:
        items = []
    if not items:
        body.attribute(name, value)
        return
    for item in items:
        if isinstance(item, dict):
            body.block(name, _nested_body(item, nested))


def _nested_body(values: Mapping[str, Any], properties: Mapping[str, Any]) -> Body:
    body = Body()
    for key in sorted(values):
        prop = properties.get(key) or {}
        marker = prop.get("x-tf-block")
        if isinstance(marker, str):
            _emit_block(body, key, marker, prop, values[key])
        else:
            body.attribute(key, values[key])
    return body


def _block_properties(schema: Mapping[str, Any]) -> Mapping[str, Any]:
    item = schema.get("items") if schema.get("type") == "array" else schema
    return (item or {}).get("properties") or {}


def _emit(rendered: _Rendered, component: _Component, body: Body) -> None:
    lines = hcl.block("resource", body, labels=[component.kind, component.handle])
    header = hcl.comment(
        f"octopoda: component={encode(IdPrefix.COMPONENT, component.id)} kind={component.kind}"
    )
    rendered.blocks.append(Block(component.kind, component.handle, body, header))
    rendered.components += 1
    rendered.addresses[component.address] = component.id
    filename = _filename(component.kind)
    chunk = hcl.document([header, *lines])
    existing = rendered.files.get(filename)
    rendered.files[filename] = chunk if existing is None else f"{existing}\n{chunk}"


def _emit_extra(rendered: _Rendered, extra: _Extra) -> None:
    lines = hcl.block("resource", extra.body, labels=[extra.kind, extra.name])
    header = hcl.comment(extra.comment) if extra.comment else None
    rendered.blocks.append(Block(extra.kind, extra.name, extra.body, header))
    chunk = hcl.document([header, *lines] if header else lines)
    filename = _filename(extra.kind)
    existing = rendered.files.get(filename)
    rendered.files[filename] = chunk if existing is None else f"{existing}\n{chunk}"


def _policy_expression(actions: Sequence[str]) -> str:
    """An HCL object for `jsonencode`; `terraform fmt` aligns object keys, so build it aligned."""
    action_list = ", ".join(json.dumps(action) for action in actions)
    return (
        "jsonencode({\n"
        "  Statement = [\n"
        "    {\n"
        f"      Action   = [{action_list}]\n"
        '      Effect   = "Allow"\n'
        '      Resource = ["*"]\n'
        "    },\n"
        "  ]\n"
        '  Version = "2012-10-17"\n'
        "})"
    )


def _emit_iam(rendered: _Rendered, renderable: Mapping[UUID, _Component]) -> None:
    if not rendered.iam:
        return
    chunks: list[str] = []
    for role_id in sorted(rendered.iam, key=str):
        role = renderable.get(role_id)
        actions = sorted(rendered.iam[role_id])
        if role is None or not actions:
            continue
        handle = f"{_slug(role.handle)}-policy"
        body = (
            Body()
            .attribute("name", handle)
            .attribute("role", Raw(f"{role.address}.id"))
            .attribute("policy", Raw(_policy_expression(actions)))
        )
        chunks.extend(hcl.block("resource", body, labels=["aws_iam_role_policy", handle]))
        chunks.append("")
        rendered.blocks.append(Block("aws_iam_role_policy", handle, body))
    if chunks:
        rendered.files["iam.tf"] = hcl.document(chunks)


# --- references ---------------------------------------------------------------------------------


def _parent_reference(via: str, parent_address: str) -> Any:
    leaf = via.rsplit(".", 1)[-1]
    target = Raw(_reference_attribute(leaf, parent_address))
    # Keep a multi-value parent as a real list so a `lb_subnet` / `db_subnet_group_subnet` edge can
    # append the second availability zone instead of replacing the parent value.
    return [target] if leaf in _MULTI_LEAVES else target


def _reference_attribute(leaf: str, address: str) -> str:  # noqa: PLR0911 - one branch per provider quirk
    if address.startswith("aws_s3vectors_vector_bucket.") and leaf == "vector_bucket_name":
        return f"{address}.vector_bucket_name"
    if address.startswith("aws_bedrockagentcore_agent_runtime.") and leaf == "agent_runtime_id":
        return f"{address}.agent_runtime_id"
    if address.startswith("aws_bedrockagentcore_gateway.") and leaf == "gateway_identifier":
        return f"{address}.gateway_id"
    if address.startswith("aws_bedrock_guardrail.") and leaf == "guardrail_arn":
        return f"{address}.guardrail_arn"
    if leaf.endswith("_arn"):
        return f"{address}.arn"
    if leaf.endswith("_name"):
        return f"{address}.name"
    return f"{address}.id"


def _edge_rule(rule: KindRule, target_kind: str, intent: str) -> EdgeRuleDTO | None:
    """The catalog rule for this exact (target, intent); a lambda→S3 `writes_to` is not `reads_from`."""
    return next(
        (edge for edge in rule.connections if edge.kind == target_kind and intent in edge.intents),
        None,
    )


def _compile_env_ref(target: _Component, config: dict[str, Any]) -> None:
    name = re.sub(r"[^A-Za-z0-9]", "_", target.handle).upper()
    attribute = _REFERENCE_ATTRIBUTE.get(target.kind, "id")
    environment = config.get("environment")
    if isinstance(environment, list) and len(environment) == 1:
        environment = environment[0]
    if not isinstance(environment, dict):
        environment = {}
    variables = environment.get("variables")
    if not isinstance(variables, dict):
        variables = {}
    variables[name] = Raw(f"{target.address}.{attribute}")
    environment["variables"] = variables
    config["environment"] = environment


def _compile_route_gateway(target: _Component, config: dict[str, Any]) -> None:
    """A route's target is a gateway: IGW/NAT/endpoint attributes are provider-specific."""
    if target.kind == "aws_internet_gateway":
        config["gateway_id"] = Raw(f"{target.address}.id")
    elif target.kind == "aws_nat_gateway":
        config["nat_gateway_id"] = Raw(f"{target.address}.id")
    elif target.kind == "aws_vpc_endpoint":
        config["vpc_endpoint_id"] = Raw(f"{target.address}.id")
    else:
        config["gateway_id"] = Raw(f"{target.address}.id")


def _compile_http_api(source: _Component, target: _Component, rendered: _Rendered) -> None:
    """API Gateway ``$default`` Lambda proxy: integration → route → stage → permission."""
    base = f"{_slug(source.handle)}-{_slug(target.handle)}"
    integration = f"{base}-integration"
    if any(extra.name == integration for extra in rendered.extras):
        return
    api_id = Raw(f"{source.address}.id")
    rendered.extras.append(
        _Extra(
            "aws_apigatewayv2_integration",
            integration,
            Body()
            .attribute("api_id", api_id)
            .attribute("integration_type", "AWS_PROXY")
            .attribute("integration_uri", Raw(f"{target.address}.invoke_arn"))
            .attribute("payload_format_version", "2.0"),
            comment=f"octopoda: {source.handle} routes to {target.handle}",
        )
    )
    rendered.extras.append(
        _Extra(
            "aws_apigatewayv2_route",
            f"{base}-route",
            Body()
            .attribute("api_id", api_id)
            .attribute("route_key", "$default")
            .attribute(
                "target",
                Raw(f'"integrations/${{aws_apigatewayv2_integration.{integration}.id}}"'),
            ),
        )
    )
    rendered.extras.append(
        _Extra(
            "aws_apigatewayv2_stage",
            f"{base}-stage",
            Body().attribute("api_id", api_id).attribute("name", "$default").attribute("auto_deploy", True),
        )
    )
    permission = f"{base}-invoke"
    rendered.extras.append(
        _Extra(
            "aws_lambda_permission",
            permission,
            Body()
            .attribute("statement_id", permission)
            .attribute("action", "lambda:InvokeFunction")
            .attribute("function_name", Raw(f"{target.address}.function_name"))
            .attribute("principal", "apigateway.amazonaws.com")
            .attribute("source_arn", Raw(f'"${{{source.address}.execution_arn}}/*/*"')),
        )
    )


def _ensure_dynamodb_attributes(config: dict[str, Any]) -> None:
    """The provider needs an ``attribute`` block for the partition/sort keys."""
    if config.get("attribute"):
        return
    hash_key = config.get("hash_key")
    if not isinstance(hash_key, str) or not hash_key:
        return
    attributes: list[dict[str, str]] = [{"name": hash_key, "type": "S"}]
    range_key = config.get("range_key")
    if isinstance(range_key, str) and range_key and range_key != hash_key:
        attributes.append({"name": range_key, "type": "S"})
    config["attribute"] = attributes


def _compile_sns_subscription(source: _Component, target: _Component, rendered: _Rendered) -> None:
    """Topic → SQS/Lambda subscription, plus the queue policy or Lambda permission."""
    base = f"{_slug(source.handle)}-{_slug(target.handle)}"
    subscription = f"{base}-subscription"
    if any(extra.name == subscription for extra in rendered.extras):
        return
    protocol = "sqs" if target.kind == "aws_sqs_queue" else "lambda"
    body = (
        Body()
        .attribute("topic_arn", Raw(f"{source.address}.arn"))
        .attribute("protocol", protocol)
        .attribute("endpoint", Raw(f"{target.address}.arn"))
        .attribute("raw_message_delivery", True)
    )
    if target.kind == "aws_sqs_queue":
        policy = f"{base}-policy"
        body.attribute("depends_on", [Raw(f"aws_sqs_queue_policy.{policy}")])
        rendered.extras.append(
            _Extra(
                "aws_sqs_queue_policy",
                policy,
                Body()
                .attribute("queue_url", Raw(f"{target.address}.url"))
                .attribute("policy", Raw(_sns_queue_policy(source, target))),
            )
        )
    elif target.kind == "aws_lambda_function":
        permission = f"{base}-invoke"
        rendered.extras.append(
            _Extra(
                "aws_lambda_permission",
                permission,
                Body()
                .attribute("statement_id", permission)
                .attribute("action", "lambda:InvokeFunction")
                .attribute("function_name", Raw(f"{target.address}.function_name"))
                .attribute("principal", "sns.amazonaws.com")
                .attribute("source_arn", Raw(f"{source.address}.arn")),
            )
        )
    rendered.extras.append(
        _Extra(
            "aws_sns_topic_subscription",
            subscription,
            body,
            comment=f"octopoda: {source.handle} fans out to {target.handle}",
        )
    )


def _sns_queue_policy(topic: _Component, queue: _Component) -> str:
    return (
        "jsonencode({\n"
        "  Statement = [{\n"
        '    Action    = "sqs:SendMessage"\n'
        f'    Condition = {{ ArnEquals = {{ "aws:SourceArn" = {topic.address}.arn }} }}\n'
        '    Effect    = "Allow"\n'
        '    Principal = { Service = "sns.amazonaws.com" }\n'
        f"    Resource  = {queue.address}.arn\n"
        "  }]\n"
        '  Version = "2012-10-17"\n'
        "})"
    )


def _compile_dynamodb_stream(
    source: _Component,
    target: _Component,
    components: Mapping[UUID, _Component],
    actions: Sequence[str],
    rendered: _Rendered,
) -> None:
    """DynamoDB stream → Lambda: enable the stream and emit the event source mapping."""
    name = f"{_slug(source.handle)}-{_slug(target.handle)}"
    if any(extra.name == name for extra in rendered.extras):
        return
    rendered.extras.append(
        _Extra(
            "aws_lambda_event_source_mapping",
            name,
            Body()
            .attribute("event_source_arn", Raw(f"{source.address}.stream_arn"))
            .attribute("function_name", Raw(f"{target.address}.arn"))
            .attribute("starting_position", "LATEST")
            .attribute("batch_size", 10)
            .attribute("enabled", True),
            comment=f"octopoda: {source.handle} stream triggers {target.handle}",
        )
    )
    role = _role_of(target, components)
    if role is None:
        rendered.warn(
            UNCOMPILED,
            f"{source.handle} → {target.address}: the Lambda has no IAM role for the stream policy",
            address=source.address,
        )
        return
    rendered.iam.setdefault(role.id, set()).update(actions or _DYNAMODB_STREAM_ACTIONS)


def _compile_event_target(source: _Component, target: _Component, rendered: _Rendered) -> None:
    """EventBridge rule → Lambda/SQS target, plus the resource policy."""
    base = f"{_slug(source.handle)}-{_slug(target.handle)}"
    target_name = f"{base}-target"
    if any(extra.name == target_name for extra in rendered.extras):
        return
    rendered.extras.append(
        _Extra(
            "aws_cloudwatch_event_target",
            target_name,
            Body()
            .attribute("rule", Raw(f"{source.address}.name"))
            .attribute("event_bus_name", Raw(f"{source.address}.event_bus_name"))
            .attribute("arn", Raw(f"{target.address}.arn"))
            .attribute("target_id", target_name),
            comment=f"octopoda: {source.handle} routes to {target.handle}",
        )
    )
    if target.kind == "aws_lambda_function":
        permission = f"{base}-invoke"
        rendered.extras.append(
            _Extra(
                "aws_lambda_permission",
                permission,
                Body()
                .attribute("statement_id", permission)
                .attribute("action", "lambda:InvokeFunction")
                .attribute("function_name", Raw(f"{target.address}.function_name"))
                .attribute("principal", "events.amazonaws.com")
                .attribute("source_arn", Raw(f"{source.address}.arn")),
            )
        )
    elif target.kind == "aws_sqs_queue":
        policy = f"{base}-policy"
        rendered.extras.append(
            _Extra(
                "aws_sqs_queue_policy",
                policy,
                Body()
                .attribute("queue_url", Raw(f"{target.address}.url"))
                .attribute("policy", Raw(_event_queue_policy(source, target))),
            )
        )


def _event_queue_policy(rule: _Component, queue: _Component) -> str:
    return (
        "jsonencode({\n"
        "  Statement = [{\n"
        '    Action    = "sqs:SendMessage"\n'
        f'    Condition = {{ ArnEquals = {{ "aws:SourceArn" = {rule.address}.arn }} }}\n'
        '    Effect    = "Allow"\n'
        '    Principal = { Service = "events.amazonaws.com" }\n'
        f"    Resource  = {queue.address}.arn\n"
        "  }]\n"
        '  Version = "2012-10-17"\n'
        "})"
    )


def _compile_cdn_origin(
    source: _Component, target: _Component, config: dict[str, Any], rendered: _Rendered
) -> None:
    """CloudFront origin for an S3 bucket (OAC + bucket policy) or an ALB."""
    origin: dict[str, Any] = {"origin_id": target.handle}
    if target.kind == "aws_s3_bucket":
        oac = f"{_slug(source.handle)}-{_slug(target.handle)}-oac"
        rendered.extras.append(
            _Extra(
                "aws_cloudfront_origin_access_control",
                oac,
                Body()
                .attribute("name", oac)
                .attribute("origin_access_control_origin_type", "s3")
                .attribute("signing_behavior", "always")
                .attribute("signing_protocol", "sigv4"),
            )
        )
        origin["domain_name"] = Raw(f"{target.address}.bucket_regional_domain_name")
        origin["origin_access_control_id"] = Raw(f"aws_cloudfront_origin_access_control.{oac}.id")
        rendered.extras.append(
            _Extra(
                "aws_s3_bucket_policy",
                f"{_slug(source.handle)}-{_slug(target.handle)}-policy",
                Body()
                .attribute("bucket", Raw(f"{target.address}.id"))
                .attribute("policy", Raw(_cloudfront_bucket_policy(source, target))),
            )
        )
    else:
        origin["domain_name"] = Raw(f"{target.address}.dns_name")
        origin["custom_origin_config"] = [
            {
                "http_port": 80,
                "https_port": 443,
                "origin_protocol_policy": "https-only",
                "origin_ssl_protocols": ["TLSv1.2"],
            }
        ]
    origins = config.setdefault("origin", [])
    if isinstance(origins, list):
        origins.append(origin)
    config.setdefault(
        "default_cache_behavior",
        [
            {
                "target_origin_id": target.handle,
                "viewer_protocol_policy": "redirect-to-https",
                "allowed_methods": ["GET", "HEAD", "OPTIONS"],
                "cached_methods": ["GET", "HEAD"],
                "forwarded_values": [{"query_string": False, "cookies": [{"forward": "none"}]}],
                "min_ttl": 0,
                "default_ttl": 3600,
                "max_ttl": 86400,
                "compress": True,
            }
        ],
    )
    config.setdefault("restrictions", [{"geo_restriction": [{"restriction_type": "none"}]}])
    config.setdefault("viewer_certificate", [{"cloudfront_default_certificate": True}])


def _cloudfront_bucket_policy(distribution: _Component, bucket: _Component) -> str:
    return (
        "jsonencode({\n"
        "  Statement = [{\n"
        '    Action    = "s3:GetObject"\n'
        f'    Condition = {{ StringEquals = {{ "AWS:SourceArn" = {distribution.address}.arn }} }}\n'
        '    Effect    = "Allow"\n'
        '    Principal = { Service = "cloudfront.amazonaws.com" }\n'
        f'    Resource  = "${{{bucket.address}.arn}}/*"\n'
        "  }]\n"
        '  Version = "2012-10-17"\n'
        "})"
    )


def _compile_dns_alias(source: _Component, target: _Component, config: dict[str, Any]) -> None:
    """Route 53 alias record to CloudFront or an ALB."""
    if target.kind == "aws_cloudfront_distribution":
        alias: dict[str, Any] = {
            "name": Raw(f"{target.address}.domain_name"),
            "zone_id": "Z2FDTNDATAQYW2",
            "evaluate_target_health": False,
        }
    else:
        alias = {
            "name": Raw(f"{target.address}.dns_name"),
            "zone_id": Raw(f"{target.address}.zone_id"),
            "evaluate_target_health": False,
        }
    config["alias"] = [alias]
    config.pop("ttl", None)
    config.pop("records", None)


def _compile_acm_attachment(source: _Component, target: _Component, config: dict[str, Any]) -> None:
    """Attach an ACM certificate to a distribution or an ALB listener."""
    if source.kind == "aws_cloudfront_distribution":
        config["viewer_certificate"] = [
            {
                "acm_certificate_arn": Raw(f"{target.address}.arn"),
                "ssl_support_method": "sni-only",
                "minimum_protocol_version": "TLSv1.2_2021",
            }
        ]
    elif source.kind == "aws_lb_listener":
        config["certificate_arn"] = Raw(f"{target.address}.arn")


def _ecs_network_config(config: dict[str, Any]) -> dict[str, Any]:
    value = config.get("network_configuration")
    if isinstance(value, dict):
        block = value
        config["network_configuration"] = [block]
    elif isinstance(value, list):
        if not value:
            value.append({})
        block = value[0]
        if not isinstance(block, dict):
            block = {}
            value[0] = block
    else:
        block = {}
        config["network_configuration"] = [block]
    return block


def _compile_ecs_subnet(target: _Component, config: dict[str, Any]) -> None:
    block = _ecs_network_config(config)
    subnets = block.setdefault("subnets", [])
    if isinstance(subnets, list):
        subnets.append(Raw(f"{target.address}.id"))
    block.setdefault("assign_public_ip", False)


def _compile_ecs_security_group(target: _Component, config: dict[str, Any]) -> None:
    block = _ecs_network_config(config)
    groups = block.setdefault("security_groups", [])
    if isinstance(groups, list):
        groups.append(Raw(f"{target.address}.id"))


def _compile_lb_subnet(target: _Component, config: dict[str, Any], properties: Mapping[str, Any]) -> None:
    """An ALB needs one subnet per availability zone; the parent supplies the first."""
    _append_path(config, properties, "subnets", Raw(f"{target.address}.id"))


def _compile_db_subnet_group_subnet(
    target: _Component, config: dict[str, Any], properties: Mapping[str, Any]
) -> None:
    """A DB subnet group needs one subnet per AZ; the parent supplies the first."""
    _append_path(config, properties, "subnet_ids", Raw(f"{target.address}.id"))


def _compile_listener_target_group(target: _Component, config: dict[str, Any]) -> None:
    """The listener's default action forwards to the target group it routes to."""
    config["default_action"] = [{"type": "forward", "target_group_arn": Raw(f"{target.address}.arn")}]


def _compile_gateway_target_lambda(target: _Component, config: dict[str, Any]) -> None:
    """An AgentCore MCP target backed by a Lambda exposes its tool schema from that function."""
    config["target_configuration"] = [
        {
            "mcp": [
                {
                    "lambda": [
                        {
                            "lambda_arn": Raw(f"{target.address}.arn"),
                            "tool_schema": [
                                {
                                    "inline_payload": [
                                        {
                                            "name": _slug(target.handle),
                                            "description": f"Tool exposed by {target.handle}",
                                            "input_schema": [{"type": "object"}],
                                        }
                                    ]
                                }
                            ],
                        }
                    ]
                }
            ]
        }
    ]


def _compile_agent_guardrail(target: _Component, config: dict[str, Any]) -> None:
    """A guardrail version pins the identifier and version the agent enforces."""
    config["guardrail_configuration"] = [
        {
            "guardrail_identifier": Raw(f"{target.address}.guardrail_arn"),
            "guardrail_version": Raw(f"{target.address}.version"),
        }
    ]


def _compile_kb_data_source(target: _Component, config: dict[str, Any]) -> None:
    """A knowledge-base data source ingests the S3 bucket it reads from."""
    config["data_source_configuration"] = [
        {"type": "S3", "s3_configuration": [{"bucket_arn": Raw(f"{target.address}.arn")}]}
    ]


def _compile_ecs_load_balancer(source: _Component, target: _Component, config: dict[str, Any]) -> None:
    load_balancers = config.setdefault("load_balancer", [])
    if not isinstance(load_balancers, list) or load_balancers:
        return
    container_name = config.get("container_name") or "app"
    raw_port = config.get("container_port") or 80
    try:
        container_port = int(raw_port)
    except (TypeError, ValueError):
        container_port = 80
    load_balancers.append(
        {
            "target_group_arn": Raw(f"{target.address}.arn"),
            "container_name": str(container_name),
            "container_port": container_port,
        }
    )


def _compile_agentcore_artifact(target: _Component, config: dict[str, Any]) -> None:
    config["agent_runtime_artifact"] = [
        {
            "container_configuration": [
                {"container_uri": Raw(f'"${{{target.address}.repository_url}}:latest"')}
            ]
        }
    ]


def _compile_knowledge_base_storage(
    source: _Component,
    target: _Component,
    components: Mapping[UUID, _Component],
    config: dict[str, Any],
) -> None:
    parent = components.get(target.parent_id) if target.parent_id is not None else None
    bucket_arn = (
        Raw(f"{parent.address}.vector_bucket_arn")
        if parent is not None and parent.kind == "aws_s3vectors_vector_bucket"
        else Raw(f"{target.address}.vector_bucket_name")
    )
    config.setdefault("knowledge_base_configuration", [{"type": "VECTOR"}])
    config["storage_configuration"] = [
        {
            "type": "S3_VECTORS",
            "s3_vectors_configuration": [
                {
                    "index_arn": Raw(f"{target.address}.index_arn"),
                    "index_name": Raw(f"{target.address}.index_name"),
                    "vector_bucket_arn": bucket_arn,
                }
            ],
        }
    ]


def _compile_event_source_mapping(
    source: _Component,
    target: _Component,
    components: Mapping[UUID, _Component],
    actions: Sequence[str],
    rendered: _Rendered,
) -> None:
    """SQS → Lambda is a resource of its own, not an argument of either component."""
    name = f"{_slug(source.handle)}-{_slug(target.handle)}"
    if any(extra.name == name for extra in rendered.extras):
        return
    body = (
        Body()
        .attribute("event_source_arn", Raw(f"{source.address}.arn"))
        .attribute("function_name", Raw(f"{target.address}.arn"))
        .attribute("batch_size", 10)
        .attribute("enabled", True)
    )
    rendered.extras.append(
        _Extra(
            "aws_lambda_event_source_mapping",
            name,
            body,
            comment=f"octopoda: {source.handle} triggers {target.handle}",
        )
    )
    role = _role_of(target, components)
    if role is None:
        rendered.warn(
            UNCOMPILED,
            f"{source.handle} → {target.address}: the Lambda has no IAM role for the trigger policy",
            address=source.address,
        )
        return
    rendered.iam.setdefault(role.id, set()).update(actions or _SQS_TRIGGER_ACTIONS)


def _role_of(component: _Component, components: Mapping[UUID, _Component]) -> _Component | None:
    """The IAM role a component runs as: a companion it owns, or the handle it references."""
    # A companion role is owned *by* the component (`candidate.owned_by_id == component.id`).
    for item in components.values():
        if item.owned_by_id == component.id and item.kind == "aws_iam_role":
            return item
    value = component.overrides.get("role")
    if isinstance(value, str):
        return next(
            (item for item in components.values() if item.kind == "aws_iam_role" and item.handle == value),
            None,
        )
    if isinstance(value, Raw) and value.expression.startswith("aws_iam_role."):
        handle = value.expression.split(".")[1]
        return next(
            (item for item in components.values() if item.kind == "aws_iam_role" and item.handle == handle),
            None,
        )
    return None


def _resolve_references(
    component: _Component, components: Mapping[UUID, _Component], config: dict[str, Any]
) -> None:
    """Turn a handle authored in a reference attribute into an HCL reference.

    The IaC agent writes `role = "notifications-exec-role"`; Terraform needs
    `aws_iam_role.notifications-exec-role.arn`. The importer's data already has the same shape.
    """
    by_handle = {item.handle: item for item in components.values()}
    for attribute, default in _REFERENCE_COMPONENT.items():
        kind, target_attribute = _REFERENCE_BY_OWNER.get((component.kind, attribute), default)
        value = config.get(attribute)
        if not isinstance(value, str):
            continue
        referenced = by_handle.get(value)
        if referenced is None or referenced.kind != kind:
            continue
        config[attribute] = Raw(f"{referenced.address}.{target_attribute}")


# --- helpers ------------------------------------------------------------------------------------


def _properties(rule: KindRule | None) -> Mapping[str, Any]:
    if rule is None or not isinstance(rule.schema, dict):
        return {}
    properties = rule.schema.get("properties")
    return properties if isinstance(properties, dict) else {}


def _append_path(config: dict[str, Any], properties: Mapping[str, Any], path: str, value: Any) -> None:
    node = _descend(config, properties, path)
    leaf = path.rsplit(".", 1)[-1]
    existing = node.get(leaf)
    items = existing if isinstance(existing, list) else []
    items.append(value)
    node[leaf] = items


def _set_path(config: dict[str, Any], properties: Mapping[str, Any], path: str, value: Any) -> None:
    _descend(config, properties, path)[path.rsplit(".", 1)[-1]] = value


def _descend(config: dict[str, Any], properties: Mapping[str, Any], path: str) -> dict[str, Any]:
    node = config
    node_props: Mapping[str, Any] = properties
    parts = path.split(".")
    for part in parts[:-1]:
        prop = node_props.get(part) or {}
        if prop.get("type") == "array" or prop.get("x-tf-block") == "list":
            items = node.get(part)
            if not isinstance(items, list) or not items:
                items = [{}]
                node[part] = items
            node = items[0]
            node_props = (prop.get("items") or {}).get("properties") or {}
        else:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
            node_props = prop.get("properties") or {}
    return node


def _redacted_paths(component: _Component) -> list[str]:
    terraform = component.extensions.get("terraform")
    if not isinstance(terraform, dict):
        return []
    redacted = terraform.get("redacted")
    return [str(path) for path in redacted] if isinstance(redacted, list) else []


def _variable_name(component: _Component, path: str) -> str:
    kind = component.kind.removeprefix("aws_")
    parts = [kind, component.handle, *path.split(".")]
    return "_".join(re.sub(r"[^a-zA-Z0-9]+", "_", code).strip("_").lower() for code in parts)


def _topological_order(components: Mapping[UUID, _Component]) -> list[UUID]:
    """Parents before children, then address — the order a reviewer expects to read."""
    children: dict[UUID, list[UUID]] = {}
    roots: list[UUID] = []
    for component in components.values():
        if component.parent_id is None or component.parent_id not in components:
            roots.append(component.id)
        else:
            children.setdefault(component.parent_id, []).append(component.id)
    for siblings in children.values():
        siblings.sort(key=lambda item: components[item].address)
    roots.sort(key=lambda item: components[item].address)

    ordered: list[UUID] = []
    seen: set[UUID] = set()

    def visit(subject: UUID) -> None:
        if subject in seen:
            return
        seen.add(subject)
        ordered.append(subject)
        for child in children.get(subject, []):
            visit(child)

    for root in roots:
        visit(root)
    for subject in sorted(components, key=lambda item: components[item].address):
        visit(subject)
    return ordered


def _terraform_type(component: _Component) -> str:
    terraform = component.extensions.get("terraform")
    if isinstance(terraform, dict) and isinstance(terraform.get("type"), str):
        return str(terraform["type"])
    return component.kind


def _deep(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _deep(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_deep(item) for item in value]
    return value


def _uuid(value: Any) -> UUID | None:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value)) if value else None
    except ValueError:
        return None


def _slug(value: str) -> str:
    return _SLUG.sub("-", value.lower()).strip("-")


def _filename(kind: str) -> str:
    return f"{kind.removeprefix('aws_')}.tf"


def _relocate_diagnostics(rendered: _Rendered, qualified: Mapping[str, str]) -> None:
    """Point diagnostics at module-qualified addresses and the file each resource now lives in."""
    moved: list[HclDiagnosticDTO] = []
    for item in rendered.diagnostics:
        address = qualified.get(item.address or "")
        if address is None:
            moved.append(item)
            continue
        domain = address.split(".", 2)[1]
        moved.append(replace(item, address=address, file=f"modules/{domain}/main.tf"))
    rendered.diagnostics = moved


def _bundle_hash(files: Mapping[str, str]) -> str:
    manifest = {path: hashlib.sha256(content.encode()).hexdigest() for path, content in files.items()}
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


__all__ = ["RenderedComponent", "TerraformExporter", "component_configs"]

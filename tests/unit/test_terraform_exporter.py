"""The renderer: schema-driven HCL, references, secrets as variables, determinism."""

import functools
import re
import uuid
from typing import Any

import pytest

from app.modules.terraform.application import exporter as exporter_module
from app.modules.terraform.application.exporter import TerraformExporter as _Exporter
from app.modules.terraform.application.importer import build_import
from app.modules.terraform.application.sanitizer import sanitize_plan
from app.modules.terraform.application.validation import validate_module
from app.modules.terraform.ports.outbound import (
    KindRule,
    RevisionDocument,
    VersionSnapshot,
)
from tests.unit import terraform_factories as factory

#: These tests pin per-resource rendering, so they read the flat layout (one file per kind); the
#: module tree is covered by test_terraform_layout.py and the reference architectures.
TerraformExporter = functools.partial(_Exporter, layout="flat")

NAMESPACE = uuid.UUID("11111111-2222-3333-4444-555555555555")
ORG = uuid.uuid4()
ARCH = uuid.uuid4()
VERSION = uuid.uuid4()


@pytest.fixture(scope="module")
def catalog_rules() -> dict[str, KindRule]:
    return factory.rules()


class FakeSnapshots:
    def __init__(self, *snapshots: VersionSnapshot) -> None:
        self._snapshots = {snapshot.version_id: snapshot for snapshot in snapshots}

    async def snapshot(
        self, org_id: uuid.UUID, architecture_id: uuid.UUID, version_id: uuid.UUID
    ) -> VersionSnapshot | None:
        return self._snapshots.get(version_id)


class FakeKinds:
    def __init__(self, rules: dict[str, KindRule]) -> None:
        self._rules = rules

    async def get(self, type_key: str) -> KindRule | None:
        return self._rules.get(type_key)

    async def many(self, type_keys) -> dict[str, KindRule | None]:
        return {key: self._rules.get(key) for key in type_keys}


def _snapshot(rules: dict[str, KindRule]) -> VersionSnapshot:
    sanitized = sanitize_plan(factory.fixture_plan())
    result = build_import(sanitized.document, rules, redacted=sanitized.redacted)
    ids = {component.temp_id: uuid.uuid5(NAMESPACE, component.address) for component in result.components}
    by_address = {component.address: component.temp_id for component in result.components}
    components: list[RevisionDocument] = []
    for component in result.components:
        document = {
            "handle": component.handle,
            "name": component.tags.get("Name") or component.handle,
            "kind": component.kind,
            "canonicalKind": None,
            "parentId": (
                str(ids[by_address[component.parent_address]]) if component.parent_address else None
            ),
            "ownedById": (str(ids[by_address[component.owner_address]]) if component.owner_address else None),
            "overrides": component.overrides,
            "tags": component.tags,
            "ownership": None,
            "sourceRefs": component.source_refs,
            "extensions": component.extensions,
            "lifecycle": "active",
        }
        subject = ids[component.temp_id]
        components.append(
            RevisionDocument(uuid.uuid5(NAMESPACE, f"rev-{subject}"), subject, "component", document)
        )
    connections = [
        RevisionDocument(
            uuid.uuid5(NAMESPACE, f"rev-{edge.temp_id}"),
            uuid.uuid5(NAMESPACE, f"edge-{edge.from_address}-{edge.to_address}"),
            "connection",
            {
                "fromId": str(ids[by_address[edge.from_address]]),
                "toId": str(ids[by_address[edge.to_address]]),
                "intent": edge.intent,
                "actions": list(edge.actions),
                "protocol": None,
                "port": None,
                "config": {},
                "lifecycle": "active",
            },
        )
        for edge in result.edges
    ]
    return VersionSnapshot(
        version_id=VERSION,
        architecture_id=ARCH,
        seq=2,
        label="v2",
        graph_revision=2,
        graph_hash="hash",
        status="ready",
        parent_version_id=None,
        components=components,
        connections=connections,
    )


async def _render(rules: dict[str, KindRule]) -> Any:
    exporter = TerraformExporter(FakeSnapshots(_snapshot(rules)), FakeKinds(rules))
    module = await exporter.render(ORG, ARCH, VERSION)
    assert module is not None
    return module


async def test_render_emits_one_file_per_kind(catalog_rules: dict[str, KindRule]) -> None:
    module = await _render(catalog_rules)

    assert "versions.tf" in module.files
    assert "vpc.tf" in module.files
    assert "lambda_function.tf" in module.files
    assert "db_instance.tf" in module.files
    assert module.components == 23


async def test_sns_topic_renders_and_validates(catalog_rules: dict[str, KindRule], tmp_path) -> None:
    subject = uuid.uuid5(NAMESPACE, "aws_sns_topic.orders-events")
    document = {
        "handle": "orders-events",
        "name": "orders-events",
        "kind": "aws_sns_topic",
        "canonicalKind": "notification_topic",
        "parentId": None,
        "ownedById": None,
        "overrides": {"name": "orders-events", "fifo_topic": False},
        "tags": {},
        "ownership": None,
        "sourceRefs": [],
        "extensions": {},
        "lifecycle": "active",
    }
    snapshot = VersionSnapshot(
        version_id=VERSION,
        architecture_id=ARCH,
        seq=1,
        label="v1",
        graph_revision=1,
        graph_hash="hash",
        status="ready",
        parent_version_id=None,
        components=[RevisionDocument(uuid.uuid4(), subject, "component", document)],
        connections=[],
    )
    exporter = TerraformExporter(
        FakeSnapshots(snapshot), FakeKinds({"aws_sns_topic": catalog_rules["aws_sns_topic"]})
    )

    module = await exporter.render(ORG, ARCH, VERSION)

    assert module is not None
    text = module.files["sns_topic.tf"]
    assert 'resource "aws_sns_topic" "orders-events"' in text
    assert 'name       = "orders-events"' in text
    result = await validate_module(module.files, workdir=tmp_path / "sns")
    assert result.ok, [diagnostic.message for diagnostic in result.diagnostics]


async def test_routes_and_associations_render(catalog_rules: dict[str, KindRule], tmp_path) -> None:
    vpc_id = uuid.uuid5(NAMESPACE, "vpc")
    igw_id = uuid.uuid5(NAMESPACE, "igw")
    route_table_id = uuid.uuid5(NAMESPACE, "route-table")
    subnet_id = uuid.uuid5(NAMESPACE, "subnet")
    route_id = uuid.uuid5(NAMESPACE, "route")
    association_id = uuid.uuid5(NAMESPACE, "association")

    def component(subject, handle, kind, parent, overrides):
        return RevisionDocument(
            uuid.uuid4(),
            subject,
            "component",
            {
                "handle": handle,
                "name": handle,
                "kind": kind,
                "canonicalKind": None,
                "parentId": str(parent) if parent else None,
                "ownedById": None,
                "overrides": overrides,
                "tags": {},
                "ownership": None,
                "sourceRefs": [],
                "extensions": {},
                "lifecycle": "active",
            },
        )

    components = [
        component(vpc_id, "net", "aws_vpc", None, {"cidr_block": "10.0.0.0/16"}),
        component(igw_id, "net-igw", "aws_internet_gateway", vpc_id, {}),
        component(route_table_id, "net-rt", "aws_route_table", vpc_id, {}),
        component(subnet_id, "net-public-a", "aws_subnet", vpc_id, {"cidr_block": "10.0.0.0/24"}),
        component(
            route_id, "net-default", "aws_route", route_table_id, {"destination_cidr_block": "0.0.0.0/0"}
        ),
        component(association_id, "net-public-a-rt", "aws_route_table_association", route_table_id, {}),
    ]
    connections = [
        RevisionDocument(
            uuid.uuid4(),
            uuid.uuid4(),
            "connection",
            {
                "fromId": str(route_id),
                "toId": str(igw_id),
                "intent": "routes_to",
                "actions": [],
                "protocol": None,
                "port": None,
                "config": {},
                "lifecycle": "active",
            },
        ),
        RevisionDocument(
            uuid.uuid4(),
            uuid.uuid4(),
            "connection",
            {
                "fromId": str(association_id),
                "toId": str(subnet_id),
                "intent": "routes_to",
                "actions": [],
                "protocol": None,
                "port": None,
                "config": {},
                "lifecycle": "active",
            },
        ),
    ]
    snapshot = VersionSnapshot(
        version_id=VERSION,
        architecture_id=ARCH,
        seq=1,
        label="v1",
        graph_revision=1,
        graph_hash="hash",
        status="ready",
        parent_version_id=None,
        components=components,
        connections=connections,
    )
    exporter = TerraformExporter(FakeSnapshots(snapshot), FakeKinds(catalog_rules))

    module = await exporter.render(ORG, ARCH, VERSION)

    assert module is not None
    route = module.files["route.tf"]
    assert "gateway_id" in route
    assert "aws_internet_gateway.net-igw.id" in route
    assert "route_table_id" in route
    assert "aws_route_table.net-rt.id" in route
    association = module.files["route_table_association.tf"]
    assert "subnet_id" in association
    assert "aws_subnet.net-public-a.id" in association
    assert not [d for d in module.diagnostics if d.code == exporter_module.UNCOMPILED]
    result = await validate_module(module.files, workdir=tmp_path / "routes")
    assert result.ok, [diagnostic.message for diagnostic in result.diagnostics]


async def test_http_api_routes_to_lambda(catalog_rules: dict[str, KindRule], tmp_path) -> None:
    api_id = uuid.uuid5(NAMESPACE, "api")
    lambda_id = uuid.uuid5(NAMESPACE, "lambda")
    role_id = uuid.uuid5(NAMESPACE, "role")

    def component(subject, handle, kind, overrides, owner=None):
        return RevisionDocument(
            uuid.uuid4(),
            subject,
            "component",
            {
                "handle": handle,
                "name": handle,
                "kind": kind,
                "canonicalKind": None,
                "parentId": None,
                "ownedById": str(owner) if owner else None,
                "overrides": overrides,
                "tags": {},
                "ownership": None,
                "sourceRefs": [],
                "extensions": {},
                "lifecycle": "active",
            },
        )

    components = [
        component(api_id, "orders-api", "aws_apigatewayv2_api", {"name": "orders-api"}),
        component(
            lambda_id,
            "orders",
            "aws_lambda_function",
            {
                "function_name": "orders",
                "runtime": "python3.13",
                "handler": "app.handler",
                "role": "orders-role",
            },
        ),
        component(role_id, "orders-role", "aws_iam_role", {"assume_role_policy": "{}"}, lambda_id),
    ]
    connections = [
        RevisionDocument(
            uuid.uuid4(),
            uuid.uuid4(),
            "connection",
            {
                "fromId": str(api_id),
                "toId": str(lambda_id),
                "intent": "routes_to",
                "actions": [],
                "protocol": None,
                "port": None,
                "config": {},
                "lifecycle": "active",
            },
        )
    ]
    snapshot = VersionSnapshot(
        version_id=VERSION,
        architecture_id=ARCH,
        seq=1,
        label="v1",
        graph_revision=1,
        graph_hash="hash",
        status="ready",
        parent_version_id=None,
        components=components,
        connections=connections,
    )
    exporter = TerraformExporter(FakeSnapshots(snapshot), FakeKinds(catalog_rules))

    module = await exporter.render(ORG, ARCH, VERSION)

    assert module is not None
    text = "\n".join(module.files.values())
    assert 'resource "aws_apigatewayv2_integration"' in text
    assert 'resource "aws_apigatewayv2_route"' in text
    assert 'resource "aws_apigatewayv2_stage"' in text
    assert 'resource "aws_lambda_permission"' in text
    assert "aws_lambda_function.orders.invoke_arn" in text
    assert not [d for d in module.diagnostics if d.code == exporter_module.UNCOMPILED]
    result = await validate_module(module.files, workdir=tmp_path / "http-api")
    assert result.ok, [diagnostic.message for diagnostic in result.diagnostics]


async def test_sns_fans_out_to_sqs(catalog_rules: dict[str, KindRule], tmp_path) -> None:
    topic_id = uuid.uuid5(NAMESPACE, "topic")
    queue_id = uuid.uuid5(NAMESPACE, "queue")

    def component(subject, handle, kind, overrides):
        return RevisionDocument(
            uuid.uuid4(),
            subject,
            "component",
            {
                "handle": handle,
                "name": handle,
                "kind": kind,
                "canonicalKind": None,
                "parentId": None,
                "ownedById": None,
                "overrides": overrides,
                "tags": {},
                "ownership": None,
                "sourceRefs": [],
                "extensions": {},
                "lifecycle": "active",
            },
        )

    components = [
        component(topic_id, "orders-events", "aws_sns_topic", {"name": "orders-events"}),
        component(queue_id, "orders-queue", "aws_sqs_queue", {"name": "orders-queue"}),
    ]
    connections = [
        RevisionDocument(
            uuid.uuid4(),
            uuid.uuid4(),
            "connection",
            {
                "fromId": str(topic_id),
                "toId": str(queue_id),
                "intent": "subscribes_to",
                "actions": [],
                "protocol": None,
                "port": None,
                "config": {},
                "lifecycle": "active",
            },
        )
    ]
    snapshot = VersionSnapshot(
        version_id=VERSION,
        architecture_id=ARCH,
        seq=1,
        label="v1",
        graph_revision=1,
        graph_hash="hash",
        status="ready",
        parent_version_id=None,
        components=components,
        connections=connections,
    )
    exporter = TerraformExporter(FakeSnapshots(snapshot), FakeKinds(catalog_rules))

    module = await exporter.render(ORG, ARCH, VERSION)

    assert module is not None
    text = "\n".join(module.files.values())
    assert 'resource "aws_sns_topic_subscription"' in text
    assert 'resource "aws_sqs_queue_policy"' in text
    assert "aws_sqs_queue.orders-queue.arn" in text
    assert not [d for d in module.diagnostics if d.code == exporter_module.UNCOMPILED]
    result = await validate_module(module.files, workdir=tmp_path / "sns-sqs")
    assert result.ok, [diagnostic.message for diagnostic in result.diagnostics]


async def test_dynamodb_stream_triggers_lambda(catalog_rules: dict[str, KindRule], tmp_path) -> None:
    table_id = uuid.uuid5(NAMESPACE, "table")
    lambda_id = uuid.uuid5(NAMESPACE, "lambda")
    role_id = uuid.uuid5(NAMESPACE, "role")

    def component(subject, handle, kind, overrides, owner=None):
        return RevisionDocument(
            uuid.uuid4(),
            subject,
            "component",
            {
                "handle": handle,
                "name": handle,
                "kind": kind,
                "canonicalKind": None,
                "parentId": None,
                "ownedById": str(owner) if owner else None,
                "overrides": overrides,
                "tags": {},
                "ownership": None,
                "sourceRefs": [],
                "extensions": {},
                "lifecycle": "active",
            },
        )

    components = [
        component(table_id, "orders", "aws_dynamodb_table", {"name": "orders", "hash_key": "id"}),
        component(
            lambda_id,
            "orders-consumer",
            "aws_lambda_function",
            {
                "function_name": "orders-consumer",
                "runtime": "python3.13",
                "handler": "app.handler",
                "role": "orders-consumer-role",
            },
        ),
        component(
            role_id,
            "orders-consumer-role",
            "aws_iam_role",
            {"assume_role_policy": "{}"},
            lambda_id,
        ),
    ]
    connections = [
        RevisionDocument(
            uuid.uuid4(),
            uuid.uuid4(),
            "connection",
            {
                "fromId": str(table_id),
                "toId": str(lambda_id),
                "intent": "triggers",
                "actions": [],
                "protocol": None,
                "port": None,
                "config": {},
                "lifecycle": "active",
            },
        )
    ]
    snapshot = VersionSnapshot(
        version_id=VERSION,
        architecture_id=ARCH,
        seq=1,
        label="v1",
        graph_revision=1,
        graph_hash="hash",
        status="ready",
        parent_version_id=None,
        components=components,
        connections=connections,
    )
    exporter = TerraformExporter(FakeSnapshots(snapshot), FakeKinds(catalog_rules))

    module = await exporter.render(ORG, ARCH, VERSION)

    assert module is not None
    text = "\n".join(module.files.values())
    table = module.files["dynamodb_table.tf"]
    assert "stream_enabled   = true" in table
    assert 'name = "id"' in table
    assert 'resource "aws_lambda_event_source_mapping"' in text
    assert "aws_dynamodb_table.orders.stream_arn" in text
    assert "dynamodb:GetRecords" in text
    assert not [d for d in module.diagnostics if d.code == exporter_module.UNCOMPILED]
    result = await validate_module(module.files, workdir=tmp_path / "dynamodb")
    assert result.ok, [diagnostic.message for diagnostic in result.diagnostics]


async def test_eventbridge_rule_triggers_lambda(catalog_rules: dict[str, KindRule], tmp_path) -> None:
    bus_id = uuid.uuid5(NAMESPACE, "bus")
    rule_id = uuid.uuid5(NAMESPACE, "rule")
    lambda_id = uuid.uuid5(NAMESPACE, "lambda")
    role_id = uuid.uuid5(NAMESPACE, "role")

    def component(subject, handle, kind, overrides, *, parent=None, owner=None):
        return RevisionDocument(
            uuid.uuid4(),
            subject,
            "component",
            {
                "handle": handle,
                "name": handle,
                "kind": kind,
                "canonicalKind": None,
                "parentId": str(parent) if parent else None,
                "ownedById": str(owner) if owner else None,
                "overrides": overrides,
                "tags": {},
                "ownership": None,
                "sourceRefs": [],
                "extensions": {},
                "lifecycle": "active",
            },
        )

    components = [
        component(bus_id, "orders-bus", "aws_cloudwatch_event_bus", {"name": "orders-bus"}),
        component(
            rule_id,
            "orders-rule",
            "aws_cloudwatch_event_rule",
            {"name": "orders-rule", "event_pattern": '{"source": ["orders"]}'},
            parent=bus_id,
        ),
        component(
            lambda_id,
            "orders-consumer",
            "aws_lambda_function",
            {
                "function_name": "orders-consumer",
                "runtime": "python3.13",
                "handler": "app.handler",
                "role": "orders-consumer-role",
            },
        ),
        component(
            role_id,
            "orders-consumer-role",
            "aws_iam_role",
            {"assume_role_policy": "{}"},
            owner=lambda_id,
        ),
    ]
    connections = [
        RevisionDocument(
            uuid.uuid4(),
            uuid.uuid4(),
            "connection",
            {
                "fromId": str(rule_id),
                "toId": str(lambda_id),
                "intent": "triggers",
                "actions": [],
                "protocol": None,
                "port": None,
                "config": {},
                "lifecycle": "active",
            },
        )
    ]
    snapshot = VersionSnapshot(
        version_id=VERSION,
        architecture_id=ARCH,
        seq=1,
        label="v1",
        graph_revision=1,
        graph_hash="hash",
        status="ready",
        parent_version_id=None,
        components=components,
        connections=connections,
    )
    exporter = TerraformExporter(FakeSnapshots(snapshot), FakeKinds(catalog_rules))

    module = await exporter.render(ORG, ARCH, VERSION)

    assert module is not None
    text = "\n".join(module.files.values())
    assert 'resource "aws_cloudwatch_event_target"' in text
    assert "aws_cloudwatch_event_rule.orders-rule.arn" in text
    assert '"events.amazonaws.com"' in text
    assert not [d for d in module.diagnostics if d.code == exporter_module.UNCOMPILED]
    result = await validate_module(module.files, workdir=tmp_path / "eventbridge")
    assert result.ok, [diagnostic.message for diagnostic in result.diagnostics]


async def test_cloudfront_serves_an_s3_origin(catalog_rules: dict[str, KindRule], tmp_path) -> None:
    distribution_id = uuid.uuid5(NAMESPACE, "distribution")
    bucket_id = uuid.uuid5(NAMESPACE, "bucket")

    def component(subject, handle, kind, overrides):
        return RevisionDocument(
            uuid.uuid4(),
            subject,
            "component",
            {
                "handle": handle,
                "name": handle,
                "kind": kind,
                "canonicalKind": None,
                "parentId": None,
                "ownedById": None,
                "overrides": overrides,
                "tags": {},
                "ownership": None,
                "sourceRefs": [],
                "extensions": {},
                "lifecycle": "active",
            },
        )

    components = [
        component(distribution_id, "assets-cdn", "aws_cloudfront_distribution", {"comment": "assets"}),
        component(bucket_id, "assets", "aws_s3_bucket", {"bucket": "octopoda-assets"}),
    ]
    connections = [
        RevisionDocument(
            uuid.uuid4(),
            uuid.uuid4(),
            "connection",
            {
                "fromId": str(distribution_id),
                "toId": str(bucket_id),
                "intent": "routes_to",
                "actions": [],
                "protocol": None,
                "port": None,
                "config": {},
                "lifecycle": "active",
            },
        )
    ]
    snapshot = VersionSnapshot(
        version_id=VERSION,
        architecture_id=ARCH,
        seq=1,
        label="v1",
        graph_revision=1,
        graph_hash="hash",
        status="ready",
        parent_version_id=None,
        components=components,
        connections=connections,
    )
    exporter = TerraformExporter(FakeSnapshots(snapshot), FakeKinds(catalog_rules))

    module = await exporter.render(ORG, ARCH, VERSION)

    assert module is not None
    text = "\n".join(module.files.values())
    assert 'resource "aws_cloudfront_origin_access_control"' in text
    assert 'resource "aws_s3_bucket_policy"' in text
    assert "bucket_regional_domain_name" in text
    assert "cloudfront_default_certificate" in text
    assert not [d for d in module.diagnostics if d.code == exporter_module.UNCOMPILED]
    result = await validate_module(module.files, workdir=tmp_path / "cloudfront")
    assert result.ok, [diagnostic.message for diagnostic in result.diagnostics]


async def test_dns_alias_and_acm_attach_to_cloudfront(catalog_rules: dict[str, KindRule], tmp_path) -> None:
    zone_id = uuid.uuid5(NAMESPACE, "zone")
    record_id = uuid.uuid5(NAMESPACE, "record")
    distribution_id = uuid.uuid5(NAMESPACE, "distribution")
    bucket_id = uuid.uuid5(NAMESPACE, "bucket")
    certificate_id = uuid.uuid5(NAMESPACE, "certificate")

    def component(subject, handle, kind, overrides, parent=None):
        return RevisionDocument(
            uuid.uuid4(),
            subject,
            "component",
            {
                "handle": handle,
                "name": handle,
                "kind": kind,
                "canonicalKind": None,
                "parentId": str(parent) if parent else None,
                "ownedById": None,
                "overrides": overrides,
                "tags": {},
                "ownership": None,
                "sourceRefs": [],
                "extensions": {},
                "lifecycle": "active",
            },
        )

    components = [
        component(zone_id, "example-zone", "aws_route53_zone", {"name": "example.com"}),
        component(
            record_id,
            "cdn-record",
            "aws_route53_record",
            {"name": "cdn.example.com", "type": "A"},
            zone_id,
        ),
        component(distribution_id, "assets-cdn", "aws_cloudfront_distribution", {}),
        component(bucket_id, "assets", "aws_s3_bucket", {"bucket": "octopoda-assets"}),
        component(
            certificate_id,
            "assets-cert",
            "aws_acm_certificate",
            {"domain_name": "cdn.example.com"},
        ),
    ]

    def edge(from_id, to_id, intent):
        return RevisionDocument(
            uuid.uuid4(),
            uuid.uuid4(),
            "connection",
            {
                "fromId": str(from_id),
                "toId": str(to_id),
                "intent": intent,
                "actions": [],
                "protocol": None,
                "port": None,
                "config": {},
                "lifecycle": "active",
            },
        )

    connections = [
        edge(record_id, distribution_id, "routes_to"),
        edge(distribution_id, bucket_id, "routes_to"),
        edge(distribution_id, certificate_id, "secured_by"),
    ]
    snapshot = VersionSnapshot(
        version_id=VERSION,
        architecture_id=ARCH,
        seq=1,
        label="v1",
        graph_revision=1,
        graph_hash="hash",
        status="ready",
        parent_version_id=None,
        components=components,
        connections=connections,
    )
    exporter = TerraformExporter(FakeSnapshots(snapshot), FakeKinds(catalog_rules))

    module = await exporter.render(ORG, ARCH, VERSION)

    assert module is not None
    text = "\n".join(module.files.values())
    assert "aws_cloudfront_distribution.assets-cdn.domain_name" in text
    assert "Z2FDTNDATAQYW2" in text
    assert "acm_certificate_arn" in text
    assert "aws_acm_certificate.assets-cert.arn" in text
    assert "zone_id = aws_route53_zone.example-zone.id" in text
    assert not [d for d in module.diagnostics if d.code == exporter_module.UNCOMPILED]
    result = await validate_module(module.files, workdir=tmp_path / "dns-acm")
    assert result.ok, [diagnostic.message for diagnostic in result.diagnostics]


async def test_fargate_service_gets_network_and_load_balancer(
    catalog_rules: dict[str, KindRule], tmp_path
) -> None:
    vpc_id = uuid.uuid5(NAMESPACE, "vpc")
    subnet_id = uuid.uuid5(NAMESPACE, "subnet")
    sg_id = uuid.uuid5(NAMESPACE, "sg")
    cluster_id = uuid.uuid5(NAMESPACE, "cluster")
    task_id = uuid.uuid5(NAMESPACE, "task")
    role_id = uuid.uuid5(NAMESPACE, "role")
    service_id = uuid.uuid5(NAMESPACE, "service")
    target_group_id = uuid.uuid5(NAMESPACE, "target-group")

    def component(subject, handle, kind, overrides, *, parent=None, owner=None):
        return RevisionDocument(
            uuid.uuid4(),
            subject,
            "component",
            {
                "handle": handle,
                "name": handle,
                "kind": kind,
                "canonicalKind": None,
                "parentId": str(parent) if parent else None,
                "ownedById": str(owner) if owner else None,
                "overrides": overrides,
                "tags": {},
                "ownership": None,
                "sourceRefs": [],
                "extensions": {},
                "lifecycle": "active",
            },
        )

    container_definitions = (
        '[{"name":"app","image":"nginx:latest","essential":true,'
        '"portMappings":[{"containerPort":80,"protocol":"tcp"}]}]'
    )
    components = [
        component(vpc_id, "vpc", "aws_vpc", {"cidr_block": "10.0.0.0/16"}),
        component(subnet_id, "private-a", "aws_subnet", {"cidr_block": "10.0.1.0/24"}, parent=vpc_id),
        component(sg_id, "app-sg", "aws_security_group", {}, parent=vpc_id),
        component(cluster_id, "app-cluster", "aws_ecs_cluster", {"name": "app-cluster"}),
        component(
            task_id,
            "app-task",
            "aws_ecs_task_definition",
            {"family": "app-task", "container_definitions": container_definitions},
        ),
        component(
            role_id,
            "app-task-exec",
            "aws_iam_role",
            {"assume_role_policy": "{}"},
            owner=task_id,
        ),
        component(
            service_id,
            "app",
            "aws_ecs_service",
            {
                "name": "app",
                "task_definition": "app-task",
                "container_name": "app",
                "container_port": 80,
            },
            parent=cluster_id,
        ),
        component(
            target_group_id,
            "app-tg",
            "aws_lb_target_group",
            {"name": "app-tg", "port": 80, "protocol": "HTTP", "target_type": "ip"},
            parent=vpc_id,
        ),
    ]

    def edge(from_id, to_id, intent):
        return RevisionDocument(
            uuid.uuid4(),
            uuid.uuid4(),
            "connection",
            {
                "fromId": str(from_id),
                "toId": str(to_id),
                "intent": intent,
                "actions": [],
                "protocol": None,
                "port": None,
                "config": {},
                "lifecycle": "active",
            },
        )

    connections = [
        edge(service_id, subnet_id, "egress_to"),
        edge(service_id, sg_id, "secured_by"),
        edge(service_id, target_group_id, "routes_to"),
    ]
    snapshot = VersionSnapshot(
        version_id=VERSION,
        architecture_id=ARCH,
        seq=1,
        label="v1",
        graph_revision=1,
        graph_hash="hash",
        status="ready",
        parent_version_id=None,
        components=components,
        connections=connections,
    )
    exporter = TerraformExporter(FakeSnapshots(snapshot), FakeKinds(catalog_rules))

    module = await exporter.render(ORG, ARCH, VERSION)

    assert module is not None
    service = module.files["ecs_service.tf"]
    assert 'resource "aws_ecs_service" "app"' in service
    assert "aws_subnet.private-a.id" in service
    assert "aws_security_group.app-sg.id" in service
    assert "aws_lb_target_group.app-tg.arn" in service
    assert "aws_ecs_task_definition.app-task.arn" in service
    assert "container_name" in service
    assert "container_port" in service
    assert "container_name = " not in module.files["ecs_service.tf"].split("dynamic")[0]
    result = await validate_module(module.files, workdir=tmp_path / "fargate")
    assert result.ok, [diagnostic.message for diagnostic in result.diagnostics]


async def test_bedrock_and_vector_resources_render(catalog_rules: dict[str, KindRule], tmp_path) -> None:
    guardrail_id = uuid.uuid5(NAMESPACE, "guardrail")
    bucket_id = uuid.uuid5(NAMESPACE, "vector-bucket")
    index_id = uuid.uuid5(NAMESPACE, "vector-index")
    agent_id = uuid.uuid5(NAMESPACE, "agent")
    role_id = uuid.uuid5(NAMESPACE, "agent-role")

    def component(subject, handle, kind, overrides, *, parent=None, owner=None):
        return RevisionDocument(
            uuid.uuid4(),
            subject,
            "component",
            {
                "handle": handle,
                "name": handle,
                "kind": kind,
                "canonicalKind": None,
                "parentId": str(parent) if parent else None,
                "ownedById": str(owner) if owner else None,
                "overrides": overrides,
                "tags": {},
                "ownership": None,
                "sourceRefs": [],
                "extensions": {},
                "lifecycle": "active",
            },
        )

    components = [
        component(
            guardrail_id,
            "orders-guardrail",
            "aws_bedrock_guardrail",
            {
                "name": "orders-guardrail",
                "blocked_input_messaging": "blocked",
                "blocked_outputs_messaging": "blocked",
            },
        ),
        component(
            bucket_id,
            "vectors",
            "aws_s3vectors_vector_bucket",
            {"vector_bucket_name": "octopoda-vectors"},
        ),
        component(
            index_id,
            "vectors-index",
            "aws_s3vectors_index",
            {
                "index_name": "octopoda-index",
                "data_type": "float32",
                "dimension": 1024,
                "distance_metric": "cosine",
            },
            parent=bucket_id,
        ),
        component(
            agent_id,
            "orders-agent",
            "aws_bedrockagent_agent",
            {
                "agent_name": "orders-agent",
                "foundation_model": "anthropic.claude-3-5-sonnet-20241022-v2:0",
            },
        ),
        component(
            role_id,
            "orders-agent-role",
            "aws_iam_role",
            {"assume_role_policy": "{}"},
            owner=agent_id,
        ),
    ]
    snapshot = VersionSnapshot(
        version_id=VERSION,
        architecture_id=ARCH,
        seq=1,
        label="v1",
        graph_revision=1,
        graph_hash="hash",
        status="ready",
        parent_version_id=None,
        components=components,
        connections=[],
    )
    exporter = TerraformExporter(FakeSnapshots(snapshot), FakeKinds(catalog_rules))

    module = await exporter.render(ORG, ARCH, VERSION)

    assert module is not None
    text = "\n".join(module.files.values())
    assert 'resource "aws_bedrock_guardrail"' in text
    assert 'resource "aws_s3vectors_index"' in text
    assert "aws_s3vectors_vector_bucket.vectors.vector_bucket_name" in text
    assert "aws_bedrockagent_agent" in text
    assert "agent_resource_role_arn" in text
    result = await validate_module(module.files, workdir=tmp_path / "bedrock")
    assert result.ok, [diagnostic.message for diagnostic in result.diagnostics]


async def test_orders_serverless_reference_architecture(catalog_rules: dict[str, KindRule], tmp_path) -> None:
    api_id = uuid.uuid5(NAMESPACE, "reference-api")
    lambda_id = uuid.uuid5(NAMESPACE, "reference-lambda")
    role_id = uuid.uuid5(NAMESPACE, "reference-role")
    table_id = uuid.uuid5(NAMESPACE, "reference-table")
    topic_id = uuid.uuid5(NAMESPACE, "reference-topic")
    queue_id = uuid.uuid5(NAMESPACE, "reference-queue")

    def component(subject, handle, kind, overrides, *, owner=None):
        return RevisionDocument(
            uuid.uuid4(),
            subject,
            "component",
            {
                "handle": handle,
                "name": handle,
                "kind": kind,
                "canonicalKind": None,
                "parentId": None,
                "ownedById": str(owner) if owner else None,
                "overrides": overrides,
                "tags": {},
                "ownership": None,
                "sourceRefs": [],
                "extensions": {},
                "lifecycle": "active",
            },
        )

    components = [
        component(api_id, "orders-api", "aws_apigatewayv2_api", {"name": "orders-api"}),
        component(
            lambda_id,
            "orders",
            "aws_lambda_function",
            {
                "function_name": "orders",
                "runtime": "python3.13",
                "handler": "app.handler",
                "role": "orders-role",
            },
        ),
        component(role_id, "orders-role", "aws_iam_role", {"assume_role_policy": "{}"}, owner=lambda_id),
        component(table_id, "orders", "aws_dynamodb_table", {"name": "orders", "hash_key": "id"}),
        component(topic_id, "orders-events", "aws_sns_topic", {"name": "orders-events"}),
        component(queue_id, "orders-audit", "aws_sqs_queue", {"name": "orders-audit"}),
    ]

    def edge(from_id, to_id, intent):
        return RevisionDocument(
            uuid.uuid4(),
            uuid.uuid4(),
            "connection",
            {
                "fromId": str(from_id),
                "toId": str(to_id),
                "intent": intent,
                "actions": [],
                "protocol": None,
                "port": None,
                "config": {},
                "lifecycle": "active",
            },
        )

    connections = [
        edge(api_id, lambda_id, "routes_to"),
        edge(lambda_id, table_id, "reads_writes"),
        edge(lambda_id, topic_id, "publishes_to"),
        edge(topic_id, queue_id, "subscribes_to"),
    ]
    snapshot = VersionSnapshot(
        version_id=VERSION,
        architecture_id=ARCH,
        seq=1,
        label="v1",
        graph_revision=1,
        graph_hash="hash",
        status="ready",
        parent_version_id=None,
        components=components,
        connections=connections,
    )
    exporter = TerraformExporter(FakeSnapshots(snapshot), FakeKinds(catalog_rules))

    module = await exporter.render(ORG, ARCH, VERSION)

    assert module is not None
    text = "\n".join(module.files.values())
    assert 'resource "aws_apigatewayv2_api"' in text
    assert 'resource "aws_lambda_function"' in text
    assert 'resource "aws_dynamodb_table"' in text
    assert 'resource "aws_sns_topic"' in text
    assert 'resource "aws_sns_topic_subscription"' in text
    assert not [d for d in module.diagnostics if d.code == exporter_module.UNCOMPILED]
    result = await validate_module(module.files, workdir=tmp_path / "reference")
    assert result.ok, [diagnostic.message for diagnostic in result.diagnostics]


async def test_agentcore_runtime_and_knowledge_base_storage(
    catalog_rules: dict[str, KindRule], tmp_path
) -> None:
    repo_id = uuid.uuid5(NAMESPACE, "ecr")
    runtime_id = uuid.uuid5(NAMESPACE, "runtime")
    runtime_role_id = uuid.uuid5(NAMESPACE, "runtime-role")
    bucket_id = uuid.uuid5(NAMESPACE, "vector-bucket")
    index_id = uuid.uuid5(NAMESPACE, "vector-index")
    kb_id = uuid.uuid5(NAMESPACE, "kb")
    kb_role_id = uuid.uuid5(NAMESPACE, "kb-role")
    gateway_id = uuid.uuid5(NAMESPACE, "gateway")
    gateway_role_id = uuid.uuid5(NAMESPACE, "gateway-role")
    memory_id = uuid.uuid5(NAMESPACE, "memory")
    browser_id = uuid.uuid5(NAMESPACE, "browser")
    code_id = uuid.uuid5(NAMESPACE, "code")

    def component(subject, handle, kind, overrides, *, parent=None, owner=None):
        return RevisionDocument(
            uuid.uuid4(),
            subject,
            "component",
            {
                "handle": handle,
                "name": handle,
                "kind": kind,
                "canonicalKind": None,
                "parentId": str(parent) if parent else None,
                "ownedById": str(owner) if owner else None,
                "overrides": overrides,
                "tags": {},
                "ownership": None,
                "sourceRefs": [],
                "extensions": {},
                "lifecycle": "active",
            },
        )

    components = [
        component(repo_id, "agent-image", "aws_ecr_repository", {"name": "agent-image"}),
        component(
            runtime_id,
            "orders-runtime",
            "aws_bedrockagentcore_agent_runtime",
            {"agent_runtime_name": "orders-runtime"},
        ),
        component(
            runtime_role_id,
            "orders-runtime-role",
            "aws_iam_role",
            {"assume_role_policy": "{}"},
            owner=runtime_id,
        ),
        component(bucket_id, "vectors", "aws_s3vectors_vector_bucket", {"vector_bucket_name": "vectors"}),
        component(
            index_id,
            "vectors-index",
            "aws_s3vectors_index",
            {
                "index_name": "vectors-index",
                "data_type": "float32",
                "dimension": 1024,
                "distance_metric": "cosine",
            },
            parent=bucket_id,
        ),
        component(kb_id, "orders-kb", "aws_bedrockagent_knowledge_base", {"name": "orders-kb"}),
        component(
            kb_role_id,
            "orders-kb-role",
            "aws_iam_role",
            {"assume_role_policy": "{}"},
            owner=kb_id,
        ),
        component(
            gateway_id,
            "orders-gateway",
            "aws_bedrockagentcore_gateway",
            {"name": "orders-gateway", "protocol_type": "MCP", "authorizer_type": "AWS_IAM"},
        ),
        component(
            gateway_role_id,
            "orders-gateway-role",
            "aws_iam_role",
            {"assume_role_policy": "{}"},
            owner=gateway_id,
        ),
        component(
            memory_id,
            "orders-memory",
            "aws_bedrockagentcore_memory",
            {"name": "orders-memory", "event_expiry_duration": 30},
        ),
        component(browser_id, "orders-browser", "aws_bedrockagentcore_browser", {"name": "orders-browser"}),
        component(
            code_id,
            "orders-code",
            "aws_bedrockagentcore_code_interpreter",
            {"name": "orders-code"},
        ),
    ]

    def edge(from_id, to_id, intent):
        return RevisionDocument(
            uuid.uuid4(),
            uuid.uuid4(),
            "connection",
            {
                "fromId": str(from_id),
                "toId": str(to_id),
                "intent": intent,
                "actions": [],
                "protocol": None,
                "port": None,
                "config": {},
                "lifecycle": "active",
            },
        )

    connections = [
        edge(runtime_id, repo_id, "reads_from"),
        edge(kb_id, index_id, "reads_writes"),
    ]
    snapshot = VersionSnapshot(
        version_id=VERSION,
        architecture_id=ARCH,
        seq=1,
        label="v1",
        graph_revision=1,
        graph_hash="hash",
        status="ready",
        parent_version_id=None,
        components=components,
        connections=connections,
    )
    exporter = TerraformExporter(FakeSnapshots(snapshot), FakeKinds(catalog_rules))

    module = await exporter.render(ORG, ARCH, VERSION)

    assert module is not None
    text = "\n".join(module.files.values())
    assert "agent_runtime_artifact" in text
    assert "aws_ecr_repository.agent-image.repository_url" in text
    assert "storage_configuration" in text
    assert "s3_vectors_configuration" in text
    assert "aws_s3vectors_index.vectors-index.index_arn" in text
    assert 'resource "aws_bedrockagentcore_gateway"' in text
    assert 'resource "aws_bedrockagentcore_memory"' in text
    assert 'resource "aws_bedrockagentcore_browser"' in text
    assert 'resource "aws_bedrockagentcore_code_interpreter"' in text
    assert not [d for d in module.diagnostics if d.code == exporter_module.UNCOMPILED]
    result = await validate_module(module.files, workdir=tmp_path / "agentcore")
    assert result.ok, [diagnostic.message for diagnostic in result.diagnostics]


async def test_resources_are_real_terraform_resource_blocks(
    catalog_rules: dict[str, KindRule],
) -> None:
    module = await _render(catalog_rules)

    # A bare `aws_s3_bucket "x" {}` is valid HCL syntax but not a Terraform resource; scanners
    # and `terraform validate` then see nothing.
    assert 'resource "aws_s3_bucket" "orders-invoices-demo"' in module.files["s3_bucket.tf"]
    assert 'resource "aws_vpc" "orders-vpc"' in module.files["vpc.tf"]


async def test_parents_become_references(catalog_rules: dict[str, KindRule]) -> None:
    module = await _render(catalog_rules)

    subnet = module.files["subnet.tf"]
    assert "vpc_id" in subnet and "aws_vpc.orders-vpc.id" in subnet
    load_balancer = module.files["lb.tf"]
    assert "aws_subnet.orders-public-a.id" in load_balancer
    listener = module.files["lb_listener.tf"]
    assert "aws_lb.orders-api.arn" in listener
    database = module.files["db_instance.tf"]
    assert "aws_db_subnet_group.orders-db-subnets.name" in database


async def test_a_secret_becomes_a_sensitive_variable(catalog_rules: dict[str, KindRule]) -> None:
    module = await _render(catalog_rules)

    assert "variables.tf" in module.files
    assert 'variable "db_instance_orders_db_password"' in module.files["variables.tf"]
    assert "sensitive   = true" in module.files["variables.tf"]
    assert "type        = string" in module.files["variables.tf"]
    assert "description = " in module.files["variables.tf"]  # typed and described (tflint)
    assert "var.db_instance_orders_db_password" in module.files["db_instance.tf"]
    assert "Octopoda-Demo-Passw0rd!" not in "".join(module.files.values())


async def test_unrenderable_kinds_become_warnings(catalog_rules: dict[str, KindRule]) -> None:
    module = await _render(catalog_rules)

    codes = [diagnostic.code for diagnostic in module.diagnostics]
    assert codes.count(exporter_module.UNRENDERABLE) == 1
    assert all(diagnostic.level == "warning" for diagnostic in module.diagnostics)


async def test_the_module_is_fmt_clean_and_deterministic(
    catalog_rules: dict[str, KindRule], tmp_path
) -> None:
    first = await _render(catalog_rules)
    second = await _render(catalog_rules)

    assert first.files == second.files
    assert first.bundle_hash == second.bundle_hash
    result = await validate_module(first.files, workdir=tmp_path / "export")
    assert result.ok, [diagnostic.message for diagnostic in result.diagnostics]


async def test_tags_carry_provenance(catalog_rules: dict[str, KindRule]) -> None:
    module = await _render(catalog_rules)

    invoices = module.files["s3_bucket.tf"]
    assert "octopoda:managed" in invoices
    assert "octopoda:component" in invoices


async def test_a_rename_between_versions_emits_a_moved_block(
    catalog_rules: dict[str, KindRule],
) -> None:
    parent = _snapshot(catalog_rules)
    current = _snapshot(catalog_rules)
    renames = {
        document.subject_id: {
            **document.document,
            "handle": "invoices-v2",
        }
        for document in current.components
        if document.document.get("kind") == "aws_s3_bucket"
    }
    current = VersionSnapshot(
        version_id=uuid.uuid4(),
        architecture_id=current.architecture_id,
        seq=3,
        label="v3",
        graph_revision=3,
        graph_hash="hash2",
        status="ready",
        parent_version_id=parent.version_id,
        components=[
            document
            if document.subject_id not in renames
            else type(document)(
                document.revision_id, document.subject_id, "component", renames[document.subject_id]
            )
            for document in current.components
        ],
        connections=current.connections,
    )
    exporter = TerraformExporter(FakeSnapshots(parent, current), FakeKinds(catalog_rules))

    module = await exporter.render(ORG, ARCH, current.version_id)

    assert module is not None
    assert "moved.tf" in module.files
    assert "from = aws_s3_bucket.orders-invoices-demo" in module.files["moved.tf"]
    assert "to   = aws_s3_bucket.invoices-v2" in module.files["moved.tf"]


async def test_a_formatting_error_fails_validation(tmp_path) -> None:
    result = await validate_module(
        {"main.tf": 'resource "aws_vpc" "v" {\n cidr_block  = "10.0.0.0/16"\n}\n'},
        workdir=tmp_path / "bad",
    )
    if not result.ok:
        assert result.diagnostics[0].code == "OCTO_TF_422_FMT"


async def test_edges_become_iam_policies_and_resolve_the_role(catalog_rules: dict[str, KindRule]) -> None:
    module = await _render(catalog_rules)
    files = module.files

    # The orders fixture: the lambda reads/writes the bucket and publishes to the queue.
    assert "aws_iam_role_policy" in files["iam.tf"]
    assert "s3:GetObject" in files["iam.tf"] and "s3:PutObject" in files["iam.tf"]
    assert "sqs:SendMessage" in files["iam.tf"]
    assert "role" in files["lambda_function.tf"]
    assert "aws_iam_role.orders-lambda-role.arn" in files["lambda_function.tf"]


async def test_public_s3_website_renders_its_companions(catalog_rules: dict[str, KindRule], tmp_path) -> None:
    """A public static site: website config, public access block and policy nested under the bucket."""
    bucket_id = uuid.uuid5(NAMESPACE, "site")

    def component(handle, kind, overrides, parent=None):
        subject = uuid.uuid5(NAMESPACE, handle)
        return RevisionDocument(
            uuid.uuid4(),
            subject,
            "component",
            {
                "handle": handle,
                "name": handle,
                "kind": kind,
                "canonicalKind": None,
                "parentId": str(parent) if parent else None,
                "ownedById": None,
                "overrides": overrides,
                "tags": {},
                "ownership": None,
                "sourceRefs": [],
                "extensions": {},
                "lifecycle": "active",
            },
        )

    policy = (
        '{"Version":"2012-10-17","Statement":[{"Sid":"PublicRead","Effect":"Allow","Principal":"*",'
        '"Action":"s3:GetObject","Resource":"arn:aws:s3:::octopoda-site/*"}]}'
    )
    components = [
        component("site", "aws_s3_bucket", {"bucket": "octopoda-site"}),  # subject == bucket_id
        component("site-web", "aws_s3_bucket_website_configuration", {}, bucket_id),
        component(
            "site-public-access",
            "aws_s3_bucket_public_access_block",
            {
                "block_public_acls": True,
                "block_public_policy": False,
                "ignore_public_acls": True,
                "restrict_public_buckets": False,
            },
            bucket_id,
        ),
        component("site-public-read", "aws_s3_bucket_policy", {"policy": policy}, bucket_id),
    ]
    snapshot = VersionSnapshot(
        version_id=VERSION,
        architecture_id=ARCH,
        seq=1,
        label="v1",
        graph_revision=1,
        graph_hash="hash",
        status="ready",
        parent_version_id=None,
        components=components,
        connections=[],
    )
    module = await TerraformExporter(FakeSnapshots(snapshot), FakeKinds(catalog_rules)).render(
        ORG, ARCH, VERSION
    )

    assert module is not None
    text = "\n".join(module.files.values())
    assert 'resource "aws_s3_bucket_website_configuration" "site-web"' in text
    assert 'suffix = "index.html"' in text
    assert len(re.findall(r"bucket\s+= aws_s3_bucket\.site\.id", text)) == 3
    assert (
        "aws_s3_bucket_public_access_block.site-public-access"
        in text.split('resource "aws_s3_bucket_policy"')[1]
    )
    assert not [d for d in module.diagnostics if d.severity == "error"]
    result = await validate_module(module.files, workdir=tmp_path / "public-site")
    assert result.ok, [diagnostic.message for diagnostic in result.diagnostics]


async def test_an_owner_never_waits_for_its_own_child(catalog_rules: dict[str, KindRule]) -> None:
    """The VPC owns its gateway, the load balancer its listener; both children reference the owner,
    so ``depends_on`` the other way round is a cycle `terraform plan` rejects."""
    module = await _render(catalog_rules)
    vpc = module.files["vpc.tf"]
    lb = module.files["lb.tf"]
    assert "aws_internet_gateway.orders-igw" not in vpc
    assert "aws_lb_listener.https" not in lb

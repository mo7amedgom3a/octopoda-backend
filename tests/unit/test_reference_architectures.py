"""The dogfood .octo fixtures: parse -> catalog -> compile -> export -> terraform validate.

These are the architectures we want to run Octopoda itself on. They are deliberately end-to-end:
a change to the DSL, the catalog definitions or the exporter shows up here as a compile diagnostic
or a Terraform validation error, not only as a missing HCL attribute.
"""

import asyncio
import uuid
from pathlib import Path
from typing import Any

import pytest

from app.modules.dsl.domain.compiler import compile_document
from app.modules.dsl.domain.graph import GraphModel
from app.modules.dsl.domain.parser import parse
from app.modules.dsl.domain.semantics import check
from app.modules.terraform.application.exporter import TerraformExporter
from app.modules.terraform.application.validation import validate_module
from app.modules.terraform.ports.outbound import RevisionDocument, VersionSnapshot
from tests.unit import terraform_factories
from tests.unit.dsl_factories import kind_index

BACKEND = Path(__file__).resolve().parents[2]
CLOUD = BACKEND / "examples" / "octopoda-cloud" / "octopoda-cloud.octo"
AI = BACKEND / "examples" / "octopoda-ai" / "octopoda-ai.octo"
PLATFORM = BACKEND / "examples" / "octopoda-platform" / "octopoda-platform.octo"
OCTOPODA = BACKEND / "examples" / "octopoda" / "octopoda.octo"
DAR = BACKEND / "examples" / "dar-al-oud" / "dar-al-oud.octo"
PLUGIN_CACHE = Path.home() / ".terraform.d" / "plugin-cache"
NAMESPACE = uuid.UUID("99999999-8888-7777-6666-555555555555")
ORG = uuid.uuid4()
ARCH = uuid.uuid4()
VERSION = uuid.uuid4()


class _Snapshots:
    def __init__(self, snapshot: VersionSnapshot) -> None:
        self._snapshot = snapshot

    async def snapshot(self, org_id: uuid.UUID, architecture_id: uuid.UUID, version_id: uuid.UUID):
        return self._snapshot


class _Kinds:
    def __init__(self, rules: dict[str, Any]) -> None:
        self._rules = rules

    async def get(self, type_key: str):
        return self._rules.get(type_key)

    async def many(self, type_keys):
        return {key: self._rules.get(key) for key in type_keys}


def _snapshot(ops: list[dict[str, Any]]) -> VersionSnapshot:
    ids: dict[str, uuid.UUID] = {
        op["component"].get("tempId") or op["component"]["handle"]: uuid.uuid5(
            NAMESPACE, op["component"]["handle"]
        )
        for op in ops
        if op["op"] == "component.add"
    }
    components: list[RevisionDocument] = []
    connections: list[RevisionDocument] = []
    for op in ops:
        if op["op"] == "component.add":
            draft = op["component"]
            subject = ids[draft.get("tempId") or draft["handle"]]
            parent = draft.get("parentId")
            owner = draft.get("ownedById")
            components.append(
                RevisionDocument(
                    uuid.uuid5(NAMESPACE, f"rev-{subject}"),
                    subject,
                    "component",
                    {
                        "handle": draft["handle"],
                        "name": draft["handle"],
                        "kind": draft["kind"],
                        "canonicalKind": None,
                        "parentId": str(ids[parent]) if parent else None,
                        "ownedById": str(ids[owner]) if owner else None,
                        "overrides": draft.get("overrides") or {},
                        "tags": {},
                        "ownership": None,
                        "sourceRefs": [],
                        "extensions": {},
                        "lifecycle": "active",
                    },
                )
            )
        elif op["op"] == "edge.add":
            draft = op["edge"]
            source = ids[draft["fromId"]]
            target = ids[draft["toId"]]
            key = f"{source}-{target}-{draft['intent']}"
            connections.append(
                RevisionDocument(
                    uuid.uuid5(NAMESPACE, f"edge-{key}"),
                    uuid.uuid5(NAMESPACE, f"er-{key}"),
                    "connection",
                    {
                        "fromId": str(source),
                        "toId": str(target),
                        "intent": draft["intent"],
                        "actions": draft.get("actions") or [],
                        "protocol": draft.get("protocol"),
                        "port": draft.get("port"),
                        "config": draft.get("config") or {},
                        "lifecycle": "active",
                    },
                )
            )
    return VersionSnapshot(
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


async def _render(path: Path, workdir: Path, layout: str = "flat"):
    source = await asyncio.to_thread(path.read_text, encoding="utf-8")
    document, parse_diagnostics = parse(source)
    resolved, diagnostics = check(document, kind_index(), architecture_name=path.stem)
    errors = [item for item in (*parse_diagnostics, *diagnostics) if item.severity == "error"]
    assert errors == [], [f"{item.code}: {item.message}" for item in errors]

    compiled = compile_document(document, resolved, GraphModel([]))
    assert compiled.diagnostics == [], [item.message for item in compiled.diagnostics]
    snapshot = _snapshot(compiled.ops)
    exporter = TerraformExporter(_Snapshots(snapshot), _Kinds(terraform_factories.rules()), layout=layout)
    module = await exporter.render(ORG, ARCH, VERSION)
    assert module is not None
    assert [item for item in module.diagnostics if item.level == "error"] == []
    result = await validate_module(
        module.files,
        workdir=workdir,
        plugin_dir=str(PLUGIN_CACHE) if PLUGIN_CACHE.is_dir() else None,
    )
    assert result.ok, [item.message for item in result.diagnostics]
    if PLUGIN_CACHE.is_dir():
        assert result.validated == "full"  # init + validate, not only fmt
    return module


@pytest.mark.skipif(not CLOUD.is_file(), reason="cloud fixture is missing")
async def test_octopoda_cloud_reference_architecture(tmp_path) -> None:
    module = await _render(CLOUD, tmp_path / "octopoda-cloud")

    text = "\n".join(module.files.values())
    # A real ALB and DB subnet group need one subnet per AZ; the parent supplies the first and
    # the `egress_to` edges append the second.
    assert "aws_subnet.octopoda-public-a.id, aws_subnet.octopoda-public-b.id" in module.files["lb.tf"]
    assert (
        "aws_subnet.octopoda-private-a.id, aws_subnet.octopoda-private-b.id"
        in module.files["db_subnet_group.tf"]
    )
    # The listener forwards to the target group it routes to.
    assert "target_group_arn = aws_lb_target_group.octopoda-tg.arn" in module.files["lb_listener.tf"]
    # A public NAT gateway needs its Elastic IP.
    assert "allocation_id     = aws_eip.octopoda-nat-eip.id" in module.files["nat_gateway.tf"]
    # Set-typed nested blocks must render as blocks, not as `parameter = [{...}]`.
    assert "parameter {" in module.files["db_parameter_group.tf"]
    assert "parameter = [" not in module.files["db_parameter_group.tf"]
    assert "inline_policy {" in module.files["iam_role.tf"]
    # The ECS -> ECR edge grants image-pull permissions on the task execution role.
    assert "ecr:GetDownloadUrlForLayer" in module.files["iam.tf"]
    assert 'resource "aws_ecs_service"' in text
    assert 'resource "aws_db_instance"' in text
    assert 'resource "aws_s3_bucket"' in text
    assert 'resource "aws_sqs_queue"' in text
    assert 'resource "aws_kms_key"' in text
    assert 'resource "aws_secretsmanager_secret"' in text
    assert 'resource "aws_cloudwatch_log_group"' in text


@pytest.mark.skipif(not AI.is_file(), reason="AI fixture is missing")
async def test_octopoda_ai_reference_architecture(tmp_path) -> None:
    module = await _render(AI, tmp_path / "octopoda-ai")

    text = "\n".join(module.files.values())
    # AgentCore runtime pulls the image from the ECR repository it reads from.
    assert (
        "aws_ecr_repository.octopoda-agent-image.repository_url"
        in module.files["bedrockagentcore_agent_runtime.tf"]
    )
    assert "agent_runtime_artifact" in text
    # The knowledge base gets an embedding model and an S3 Vectors storage configuration.
    knowledge_base = module.files["bedrockagent_knowledge_base.tf"]
    assert "amazon.titan-embed-text-v2:0" in knowledge_base
    assert "aws_s3vectors_index.octopoda-vectors-index.index_arn" in knowledge_base
    assert "aws_s3vectors_vector_bucket.octopoda-vectors.vector_bucket_arn" in knowledge_base
    # The data source reads the S3 bucket it is wired to.
    assert "aws_s3_bucket.octopoda-ai-docs.arn" in module.files["bedrockagent_data_source.tf"]
    # The MCP gateway target invokes the Lambda and carries its tool schema.
    target = module.files["bedrockagentcore_gateway_target.tf"]
    assert "aws_lambda_function.octopoda-tools.arn" in target
    assert "tool_schema" in target
    # The guardrail version is pinned onto the agent.
    assert "guardrail_configuration" in module.files["bedrockagent_agent.tf"]
    # KMS references resolve to the key ARN.
    assert "aws_kms_key.octopoda-ai-key.arn" in module.files["secretsmanager_secret.tf"]
    assert "aws_kms_key.octopoda-ai-key.arn" in module.files["bedrockagent_agent.tf"]
    # AgentCore services that require a network configuration get one.
    assert "network_configuration" in module.files["bedrockagentcore_browser.tf"]
    assert "network_configuration" in module.files["bedrockagentcore_code_interpreter.tf"]
    for resource in (
        "aws_bedrockagentcore_agent_runtime",
        "aws_bedrockagentcore_agent_runtime_endpoint",
        "aws_bedrockagentcore_gateway",
        "aws_bedrockagentcore_memory",
        "aws_bedrockagentcore_browser",
        "aws_bedrockagentcore_code_interpreter",
        "aws_bedrockagent_agent",
        "aws_bedrockagent_agent_alias",
        "aws_bedrockagent_knowledge_base",
        "aws_bedrockagent_data_source",
        "aws_bedrock_guardrail",
        "aws_bedrock_guardrail_version",
        "aws_bedrock_inference_profile",
    ):
        assert f'resource "{resource}"' in text


@pytest.mark.skipif(not PLATFORM.is_file(), reason="platform fixture is missing")
async def test_octopoda_platform_reference_architecture(tmp_path) -> None:
    module = await _render(PLATFORM, tmp_path / "octopoda-platform")

    text = "\n".join(module.files.values())
    # The sample follows the drawio platform account but omits the Proving Ground hub and the
    # billing-only management account.
    assert "Proving Ground" not in text
    assert "platform-sandbox" in module.files["instance.tf"]
    assert "aws_security_group.platform-sandbox-sg.id" in module.files["instance.tf"]
    assert "aws_ecs_service" not in text
    assert "aws_ecs_task_definition" not in text
    # Control plane: HTTP API -> Lambda, SQS/EventBridge -> worker, DynamoDB and S3.
    assert 'resource "aws_apigatewayv2_api"' in text
    assert 'resource "aws_lambda_function"' in text
    assert 'resource "aws_dynamodb_table"' in text
    assert 'resource "aws_sqs_queue"' in text
    assert 'resource "aws_cloudwatch_event_rule"' in text
    assert (
        "aws_apigatewayv2_integration.platform-api-platform-api-fn-integration.id"
        in module.files["apigatewayv2_route.tf"]
    )
    # CloudFront serves the S3 web app and uses the ACM certificate; Route 53 aliases it.
    assert (
        "aws_s3_bucket.platform-web.bucket_regional_domain_name" in module.files["cloudfront_distribution.tf"]
    )
    assert "aws_acm_certificate.platform-cert.arn" in module.files["cloudfront_distribution.tf"]
    assert "aws_cloudfront_distribution.platform-cdn" in module.files["route53_record.tf"]
    # AgentCore and Bedrock are logical containers: no Terraform resource of their own, children
    # still render and keep their parent relationships (no `platform-agentcore` resource).
    assert 'resource "aws_agentcore"' not in text
    assert 'resource "aws_bedrock"' not in text
    assert "platform-runtime" in module.files["bedrockagentcore_agent_runtime.tf"]
    assert "platform-tools-target" in module.files["bedrockagentcore_gateway_target.tf"]
    assert "aws_lambda_function.platform-tools.arn" in module.files["bedrockagentcore_gateway_target.tf"]
    assert "platform-agent" in module.files["bedrockagent_agent.tf"]
    assert "platform-kb" in module.files["bedrockagent_knowledge_base.tf"]
    assert "platform-vectors-index" in module.files["bedrockagent_knowledge_base.tf"]
    # The sandbox is an EC2 instance, not an ECS service.
    assert "t3.medium" in module.files["instance.tf"]


@pytest.mark.skipif(not OCTOPODA.is_file(), reason="octopoda fixture is missing")
async def test_octopoda_architecture_uses_lambda_agentcore_and_rds(tmp_path) -> None:
    module = await _render(OCTOPODA, tmp_path / "octopoda")

    text = "\n".join(module.files.values())
    # The application database is RDS, not DynamoDB.
    assert 'resource "aws_db_instance"' in text
    assert "aws_db_subnet_group.octopoda-db-subnets.name" in module.files["db_instance.tf"]
    assert (
        "aws_subnet.octopoda-private-a.id, aws_subnet.octopoda-private-b.id"
        in module.files["db_subnet_group.tf"]
    )
    assert "aws_db_parameter_group.octopoda-db-params.name" in module.files["db_instance.tf"]
    assert "aws_dynamodb_table" not in text
    # Sandboxes are EC2; there is no ECS service/task.
    assert "aws_subnet.octopoda-private-b.id" in module.files["instance.tf"]
    assert "aws_ecs_service" not in text
    assert "aws_ecs_task_definition" not in text
    # Lambda is the agent/tool compute, AgentCore hosts the agents, Bedrock supplies models.
    assert 'resource "aws_lambda_function"' in text
    assert "vpc_config" in module.files["lambda_function.tf"]
    assert "aws_subnet.octopoda-private-a.id" in module.files["lambda_function.tf"]
    assert "aws_security_group.octopoda-db-sg.id" in module.files["lambda_function.tf"]
    assert 'resource "aws_apigatewayv2_api"' in text
    assert "aws_lambda_function.octopoda-tools.arn" in module.files["bedrockagentcore_gateway_target.tf"]
    assert (
        "aws_ecr_repository.octopoda-agent-image.repository_url"
        in module.files["bedrockagentcore_agent_runtime.tf"]
    )
    assert 'resource "aws_agentcore"' not in text
    assert 'resource "aws_bedrock"' not in text
    # AgentCore is the agent host; Bedrock supplies models, guardrails and retrieval.
    assert "aws_bedrockagent_agent" not in text
    # Shared data plane: S3 artifacts/docs and the S3 Vectors index.
    assert 'resource "aws_s3_bucket"' in text
    assert (
        "aws_s3vectors_index.octopoda-vectors-index.index_arn"
        in module.files["bedrockagent_knowledge_base.tf"]
    )


@pytest.mark.skipif(not DAR.is_file(), reason="Dar Al-Oud fixture is missing")
async def test_dar_al_oud_store_uses_public_s3_lambda_and_aurora(tmp_path) -> None:
    module = await _render(DAR, tmp_path / "dar-al-oud")

    text = "\n".join(module.files.values())
    # Public product images: a bucket policy for s3:GetObject and public access allowed.
    assert "arn:aws:s3:::dar-al-oud-images/*" in module.files["s3_bucket_policy.tf"]
    access = module.files["s3_bucket_public_access_block.tf"]
    assert "block_public_policy     = false" in access
    assert "restrict_public_buckets = false" in access
    assert 'resource "aws_s3_bucket_policy" "dar-images-policy"' in text
    # Lambda is the backend, behind HTTP API, inside the VPC.
    assert "aws_lambda_function.dar-backend" in text
    assert "aws_apigatewayv2_api.dar-api.id" in module.files["apigatewayv2_integration.tf"]
    assert "aws_subnet.dar-private-a.id" in module.files["lambda_function.tf"]
    assert "aws_security_group.dar-lambda-sg.id" in module.files["lambda_function.tf"]
    assert "IMAGE_BASE_URL" in module.files["lambda_function.tf"]
    # Aurora MySQL: cluster + db.serverless instance, not a plain RDS instance.
    assert 'resource "aws_rds_cluster"' in text
    assert 'resource "aws_rds_cluster_instance"' in text
    assert 'resource "aws_db_instance"' not in text
    assert "db.serverless" in module.files["rds_cluster_instance.tf"]
    assert "serverlessv2_scaling_configuration" in module.files["rds_cluster.tf"]
    assert "aws_subnet.dar-private-a.id, aws_subnet.dar-private-b.id" in module.files["db_subnet_group.tf"]
    assert "aws_kms_key.dar-key.arn" in module.files["rds_cluster.tf"]


@pytest.mark.parametrize("fixture", [CLOUD, AI, PLATFORM], ids=["cloud", "ai", "platform"])
async def test_reference_architecture_module_layout(fixture: Path, tmp_path) -> None:
    """The root + domain-module tree of each reference architecture passes fmt + validate."""
    if not await asyncio.to_thread(fixture.is_file):
        pytest.skip("fixture is missing")
    module = await _render(fixture, tmp_path / fixture.stem, layout="modules")

    assert {"main.tf", "providers.tf", "variables.tf", "versions.tf"} <= set(module.files)
    assert any(path.startswith("modules/") for path in module.files)
    # Every rendered resource lives in a module, and its address says which one.
    assert all(address.startswith("module.") for address in module.addresses)
    for path, content in module.files.items():
        if path.startswith("modules/") and path.endswith("main.tf"):
            assert 'resource "' in content

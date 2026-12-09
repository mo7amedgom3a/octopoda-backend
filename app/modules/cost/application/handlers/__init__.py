"""Handler registry: Terraform type key → pricing function.

A type that is known to be free is listed in ``FREE`` (priced explicitly as $0). A type in neither
map is reported as *unpriced*, never silently counted as $0.
"""

from app.modules.cost.application import kinds
from app.modules.cost.application.handlers.aurora import price_aurora_cluster, price_aurora_instance
from app.modules.cost.application.handlers.base import Handler
from app.modules.cost.application.handlers.compute import price_ebs_volume, price_instance
from app.modules.cost.application.handlers.database import price_db_instance
from app.modules.cost.application.handlers.network import (
    price_load_balancer,
    price_nat_gateway,
    price_vpc_endpoint,
)
from app.modules.cost.application.handlers.new_services import (
    price_agentcore_browser,
    price_agentcore_code,
    price_agentcore_gateway,
    price_agentcore_memory,
    price_agentcore_runtime,
    price_apigateway,
    price_bedrock_agent,
    price_cloudfront,
    price_dynamodb,
    price_ecr,
    price_ecs_task,
    price_eventbridge,
    price_kms,
    price_route53,
    price_s3vectors_bucket,
    price_s3vectors_index,
    price_secrets,
    price_sns,
)
from app.modules.cost.application.handlers.serverless import price_lambda, price_sqs
from app.modules.cost.application.handlers.storage import price_s3_bucket

REGISTRY: dict[str, Handler] = {
    kinds.INSTANCE: price_instance,
    kinds.EBS_VOLUME: price_ebs_volume,
    kinds.DB_INSTANCE: price_db_instance,
    "aws_rds_cluster": price_aurora_cluster,
    "aws_rds_cluster_instance": price_aurora_instance,
    kinds.LAMBDA: price_lambda,
    kinds.SQS_QUEUE: price_sqs,
    kinds.S3_BUCKET: price_s3_bucket,
    kinds.LOAD_BALANCER: price_load_balancer,
    kinds.NAT_GATEWAY: price_nat_gateway,
    kinds.VPC_ENDPOINT: price_vpc_endpoint,
    kinds.DYNAMODB_TABLE: price_dynamodb,
    "aws_apigatewayv2_api": price_apigateway,
    "aws_cloudfront_distribution": price_cloudfront,
    "aws_cloudwatch_event_bus": price_eventbridge,
    "aws_route53_zone": price_route53,
    "aws_sns_topic": price_sns,
    "aws_ecr_repository": price_ecr,
    "aws_ecs_task_definition": price_ecs_task,
    "aws_bedrockagent_agent": price_bedrock_agent,
    "aws_bedrockagentcore_agent_runtime": price_agentcore_runtime,
    "aws_bedrockagentcore_browser": price_agentcore_browser,
    "aws_bedrockagentcore_code_interpreter": price_agentcore_code,
    "aws_bedrockagentcore_gateway": price_agentcore_gateway,
    "aws_bedrockagentcore_memory": price_agentcore_memory,
    "aws_s3vectors_vector_bucket": price_s3vectors_bucket,
    "aws_s3vectors_index": price_s3vectors_index,
    "aws_kms_key": price_kms,
    "aws_secretsmanager_secret": price_secrets,
}

# No charge of their own. The log group is priced by the log-ingestion hidden rule, and an
# Elastic IP by the public-IPv4 rule.
FREE: frozenset[str] = frozenset(
    {
        kinds.VPC,
        kinds.SUBNET,
        kinds.LOG_GROUP,
        kinds.EIP,
        "aws_security_group",
        "aws_security_group_rule",
        "aws_vpc_security_group_ingress_rule",
        "aws_vpc_security_group_egress_rule",
        "aws_iam_role",
        "aws_iam_policy",
        "aws_iam_role_policy",
        "aws_iam_role_policy_attachment",
        "aws_route_table",
        "aws_route_table_association",
        "aws_route",
        "aws_internet_gateway",
        "aws_db_subnet_group",
        "aws_db_parameter_group",
        "aws_lb_target_group",
        "aws_lb_target_group_attachment",
        "aws_lb_listener",
        "aws_lb_listener_rule",
        "aws_lambda_permission",
        "aws_lambda_event_source_mapping",
        "aws_s3_bucket_policy",
        "aws_s3_bucket_versioning",
        "aws_s3_bucket_public_access_block",
        "aws_s3_bucket_server_side_encryption_configuration",
        "aws_sqs_queue_policy",
        "aws_apigatewayv2_integration",
        "aws_apigatewayv2_route",
        "aws_apigatewayv2_stage",
        "aws_cloudfront_origin_access_control",
        "aws_cloudwatch_event_rule",
        "aws_cloudwatch_event_target",
        "aws_route53_record",
        "aws_acm_certificate",
        "aws_acm_certificate_validation",
        "aws_sns_topic_subscription",
        "aws_ecs_cluster",
        "aws_ecs_service",  # its tasks are priced on the task definition (x desired_count)
        "aws_kms_alias",
        "aws_agentcore",
        "aws_bedrock",
        "aws_bedrock_guardrail",
        "aws_bedrock_guardrail_version",
        "aws_bedrockagent_agent_alias",
        "aws_bedrockagent_knowledge_base",
        "aws_bedrockagent_data_source",
        "aws_bedrock_inference_profile",
        "aws_bedrockagentcore_agent_runtime_endpoint",
        "aws_bedrockagentcore_gateway_target",
        "aws_bedrockagentcore_memory_strategy",
        "aws_bedrockagentcore_workload_identity",
        "aws_bedrockagentcore_oauth2_credential_provider",
        "aws_bedrockagentcore_api_key_credential_provider",
        "aws_bedrockagentcore_token_vault_cmk",
    }
)

__all__ = ["FREE", "REGISTRY", "Handler"]

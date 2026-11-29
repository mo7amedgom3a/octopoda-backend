"""Handler registry: Terraform type key → pricing function.

A type that is known to be free is listed in ``FREE`` (priced explicitly as $0). A type in neither
map is reported as *unpriced*, never silently counted as $0.
"""

from app.modules.cost.application import kinds
from app.modules.cost.application.handlers.base import Handler
from app.modules.cost.application.handlers.compute import price_ebs_volume, price_instance
from app.modules.cost.application.handlers.database import price_db_instance
from app.modules.cost.application.handlers.network import (
    price_load_balancer,
    price_nat_gateway,
    price_vpc_endpoint,
)
from app.modules.cost.application.handlers.serverless import price_lambda, price_sqs
from app.modules.cost.application.handlers.storage import price_s3_bucket

REGISTRY: dict[str, Handler] = {
    kinds.INSTANCE: price_instance,
    kinds.EBS_VOLUME: price_ebs_volume,
    kinds.DB_INSTANCE: price_db_instance,
    kinds.LAMBDA: price_lambda,
    kinds.SQS_QUEUE: price_sqs,
    kinds.S3_BUCKET: price_s3_bucket,
    kinds.LOAD_BALANCER: price_load_balancer,
    kinds.NAT_GATEWAY: price_nat_gateway,
    kinds.VPC_ENDPOINT: price_vpc_endpoint,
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
    }
)

__all__ = ["FREE", "REGISTRY", "Handler"]

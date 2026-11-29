"""Type keys the engine reasons about (Terraform resource types, decision D1)."""

VPC = "aws_vpc"
SUBNET = "aws_subnet"
NAT_GATEWAY = "aws_nat_gateway"
VPC_ENDPOINT = "aws_vpc_endpoint"
LOAD_BALANCER = "aws_lb"
LAMBDA = "aws_lambda_function"
INSTANCE = "aws_instance"
EBS_VOLUME = "aws_ebs_volume"
DB_INSTANCE = "aws_db_instance"
S3_BUCKET = "aws_s3_bucket"
SQS_QUEUE = "aws_sqs_queue"
LOG_GROUP = "aws_cloudwatch_log_group"
DYNAMODB_TABLE = "aws_dynamodb_table"
EIP = "aws_eip"

# Regional services reached over public AWS endpoints: from a private subnet they go through a NAT
# gateway unless a VPC endpoint exists.
REGIONAL_ENDPOINT_SERVICES = frozenset({S3_BUCKET, DYNAMODB_TABLE, SQS_QUEUE, "aws_sns_topic"})
# The two services with a *free* gateway endpoint.
GATEWAY_ENDPOINT_SERVICES = {S3_BUCKET: "s3", DYNAMODB_TABLE: "dynamodb"}
# Things that write request logs to CloudWatch by default.
LOGGING_COMPUTE = frozenset({LAMBDA})
# Things outside Octopoda's catalog, standing for "the internet" (an external API, users).
EXTERNAL = frozenset({"generic", "external", "internet"})

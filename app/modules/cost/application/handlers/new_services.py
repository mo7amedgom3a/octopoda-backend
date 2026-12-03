"""Request/storage pricing for the services added after the MVP eight."""

from decimal import Decimal

from app.modules.cost.application.handlers.base import config_num
from app.modules.cost.application.scope import PricingScope
from app.modules.cost.domain.inputs import ServiceSpec
from app.modules.cost.domain.value_objects import CostCategory

APIGATEWAY = "AmazonApiGateway"
CLOUDFRONT = "AmazonCloudFront"
DYNAMODB = "AmazonDynamoDB"
EVENTS = "AWSEvents"
ROUTE53 = "AmazonRoute53"
SNS = "AmazonSNS"

_READ_RATIO = Decimal("0.7")


def price_apigateway(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    scope.charge(
        service,
        label="HTTP API requests",
        category=CostCategory.REQUESTS,
        service_code=APIGATEWAY,
        sku_code="http.requests",
        quantity=usage.dec("requests_per_month"),
    )


def price_cloudfront(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    scope.charge(
        service,
        label="CloudFront HTTPS requests",
        category=CostCategory.REQUESTS,
        service_code=CLOUDFRONT,
        sku_code="requests.https",
        quantity=usage.dec("requests_per_month"),
    )
    scope.charge(
        service,
        label="CloudFront data transfer out",
        category=CostCategory.NETWORK,
        service_code=CLOUDFRONT,
        sku_code="transfer.out",
        quantity=usage.dec("egress_gb"),
    )


def price_dynamodb(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    requests = usage.dec("requests_per_month")
    read_ratio = usage.dec("read_ratio", _READ_RATIO)
    if not usage.has("read_ratio"):
        scope.assume("DynamoDB requests are 70% reads and 30% writes unless read_ratio is set.")
    scope.charge(
        service,
        label="DynamoDB read request units",
        category=CostCategory.REQUESTS,
        service_code=DYNAMODB,
        sku_code="read_units",
        quantity=requests * read_ratio,
    )
    scope.charge(
        service,
        label="DynamoDB write request units",
        category=CostCategory.REQUESTS,
        service_code=DYNAMODB,
        sku_code="write_units",
        quantity=requests * (1 - read_ratio),
    )
    scope.charge(
        service,
        label="DynamoDB table storage",
        category=CostCategory.STORAGE,
        service_code=DYNAMODB,
        sku_code="storage.standard",
        quantity=usage.dec("storage_gb"),
    )


def price_eventbridge(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    scope.charge(
        service,
        label="EventBridge published events",
        category=CostCategory.REQUESTS,
        service_code=EVENTS,
        sku_code="events",
        quantity=usage.dec("requests_per_month"),
    )


def price_route53(service: ServiceSpec, scope: PricingScope) -> None:
    zones = Decimal(str(config_num(service, "zone_count") or 1))
    scope.charge(
        service,
        label="Route 53 hosted zones",
        category=CostCategory.NETWORK,
        service_code=ROUTE53,
        sku_code="zone.month",
        quantity=zones,
    )


def price_sns(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    scope.charge(
        service,
        label="SNS publishes",
        category=CostCategory.REQUESTS,
        service_code=SNS,
        sku_code="publish.requests",
        quantity=usage.dec("requests_per_month"),
    )

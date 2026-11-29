"""S3 buckets (rate card: ``AmazonS3``, Standard storage class)."""

from decimal import Decimal

from app.modules.cost.application.scope import PricingScope
from app.modules.cost.domain.inputs import ServiceSpec
from app.modules.cost.domain.value_objects import CostCategory

S3 = "AmazonS3"
_DEFAULT_WRITE_RATIO = Decimal("0.2")


def price_s3_bucket(service: ServiceSpec, scope: PricingScope) -> None:
    usage = scope.usage(service)
    scope.charge(
        service,
        label="S3 Standard storage",
        category=CostCategory.STORAGE,
        service_code=S3,
        sku_code="storage.standard",
        quantity=usage.dec("storage_gb"),
    )
    requests = usage.dec("s3_requests_per_month", usage.dec("requests_per_month"))
    write_ratio = usage.dec("write_ratio", _DEFAULT_WRITE_RATIO)
    if not usage.has("write_ratio"):
        scope.assume("S3 requests are 20% PUT/LIST and 80% GET unless write_ratio is set.")
    scope.charge(
        service,
        label="S3 PUT/COPY/POST/LIST requests",
        category=CostCategory.REQUESTS,
        service_code=S3,
        sku_code="requests.tier1",
        quantity=requests * write_ratio,
    )
    scope.charge(
        service,
        label="S3 GET/SELECT requests",
        category=CostCategory.REQUESTS,
        service_code=S3,
        sku_code="requests.tier2",
        quantity=requests * (1 - write_ratio),
    )

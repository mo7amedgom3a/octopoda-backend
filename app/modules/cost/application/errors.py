"""Expected cost-module errors (stable ``OCTO_COST_*`` codes)."""

from typing import Any

from app.core.errors import OctopodaError

ERROR_INVALID_INPUT = "OCTO_COST_INVALID_INPUT"
ERROR_UNSUPPORTED_REGION = "OCTO_COST_UNSUPPORTED_REGION"
ERROR_UNSUPPORTED_PROVIDER = "OCTO_COST_UNSUPPORTED_PROVIDER"
ERROR_PRICES_NOT_LOADED = "OCTO_COST_PRICES_NOT_LOADED"
ERROR_INVALID_RATE_CARD = "OCTO_COST_INVALID_RATE_CARD"


class CostInputError(OctopodaError):
    status_code = 422
    code = ERROR_INVALID_INPUT


class UnsupportedRegionError(OctopodaError):
    status_code = 422
    code = ERROR_UNSUPPORTED_REGION

    def __init__(self, regions: set[str], supported: frozenset[str], **kwargs: Any) -> None:
        super().__init__(
            f"No prices are loaded for region(s) {', '.join(sorted(regions))}",
            details={"regions": sorted(regions), "supported": sorted(supported)},
            **kwargs,
        )


class PricesNotLoadedError(OctopodaError):
    status_code = 503
    code = ERROR_PRICES_NOT_LOADED

    def __init__(self, provider: str) -> None:
        super().__init__(
            f"No {provider} prices are loaded; run `make seed-cost-rates`",
            retryable=True,
        )


class RateCardError(OctopodaError):
    status_code = 422
    code = ERROR_INVALID_RATE_CARD

"""Temporal activities for the cost module (side effects: HTTP downloads, database writes)."""

from typing import Any

from temporalio import activity


@activity.defn
async def ingest_aws_offer(offer: str, region: str, force: bool = False) -> dict[str, Any]:
    """Stream one AWS offer file for one region into ``cost.skus``; heartbeats while streaming.

    The composition root is imported lazily so loading this module (the worker registry imports
    every module) does not pull it in at import time.
    """
    from app.api.deps import build_pricing_ingest_service  # noqa: PLC0415 - avoids an import cycle
    from app.core.config import get_settings  # noqa: PLC0415 - avoids an import cycle
    from app.modules.cost.infrastructure.aws_pricing import AwsPriceListClient  # noqa: PLC0415

    settings = get_settings()
    async with AwsPriceListClient(settings.cost_pricing_base_url) as client:
        service = build_pricing_ingest_service(client)
        result = await service.ingest_offer(offer, region, force=force, heartbeat=activity.heartbeat)
    return result.as_dict()


__all__ = ["ingest_aws_offer"]

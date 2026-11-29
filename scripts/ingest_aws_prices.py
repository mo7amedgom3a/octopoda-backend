"""Ingest AWS Price List bulk prices into ``cost.skus`` (phase 2 of the cost engine).

    uv run python -m scripts.ingest_aws_prices                       # every offer, configured regions
    uv run python -m scripts.ingest_aws_prices --regions us-east-1 --offers AWSLambda AmazonRDS
    uv run python -m scripts.ingest_aws_prices --force               # re-ingest unchanged files too
    uv run python -m scripts.ingest_aws_prices --temporal            # start the workflow instead

Public, unauthenticated data from pricing.us-east-1.amazonaws.com; no AWS credentials. Unchanged
files (same published version as last time) are skipped. AmazonEC2 is ~300 MB per region and is
streamed, never stored. Rate-card prices stay as the fallback for anything not ingested.
"""

import argparse
import asyncio
import uuid

from app.core.config import get_settings
from app.core.db.session import dispose_engine, init_engine
from app.modules.cost.application.ingest.aws_mappers import AWS_OFFERS


async def _direct(regions: list[str], offers: list[str], force: bool) -> int:
    from app.api.deps import build_pricing_ingest_service  # noqa: PLC0415 - heavy import
    from app.modules.cost.infrastructure.aws_pricing import AwsPriceListClient  # noqa: PLC0415

    settings = get_settings()
    init_engine(settings)
    failures = 0
    try:
        async with AwsPriceListClient(settings.cost_pricing_base_url) as client:
            service = build_pricing_ingest_service(client)
            for region in regions:
                for offer in offers:
                    try:
                        result = await service.ingest_offer(
                            offer,
                            region,
                            force=force,
                            heartbeat=lambda msg: print(f"    … {msg}", flush=True),
                        )
                    except Exception as exc:  # noqa: BLE001 - report and continue with the next file
                        failures += 1
                        print(f"  {region:15s} {offer:18s} FAILED {exc}")
                        continue
                    print(
                        f"  {region:15s} {offer:18s} {result.status:11s} skus={result.skus:4d} "
                        f"rows={result.rows_matched:5d} version={result.version}"
                        + (f" pruned={result.pruned}" if result.pruned else "")
                        + (f" MISSING={list(result.missing)}" if result.missing else "")
                        + (f" rejected={list(result.rejected)}" if result.rejected else ""),
                        flush=True,
                    )
    finally:
        await dispose_engine()
    return 1 if failures else 0


async def _temporal(regions: list[str], offers: list[str], force: bool) -> int:
    from app.core.temporal.client import connect_temporal  # noqa: PLC0415
    from app.modules.cost.workflows.workflows import PricingIngestWorkflow  # noqa: PLC0415

    settings = get_settings()
    client = await connect_temporal(settings)
    handle = await client.start_workflow(
        PricingIngestWorkflow.run,
        {"regions": regions, "offers": offers, "force": force},
        id=f"cost-pricing-ingest-manual-{uuid.uuid4().hex[:8]}",
        task_queue=settings.temporal_task_queue,
    )
    print(f"started workflow {handle.id} (watch it in the Temporal UI)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--regions", nargs="+", default=None, help="default: COST_PRICING_REGIONS")
    parser.add_argument("--offers", nargs="+", default=list(AWS_OFFERS), choices=list(AWS_OFFERS))
    parser.add_argument("--force", action="store_true", help="ingest even if the version is unchanged")
    parser.add_argument("--temporal", action="store_true", help="start PricingIngestWorkflow on the worker")
    args = parser.parse_args()
    regions = args.regions or list(get_settings().cost_pricing_regions)
    runner = _temporal if args.temporal else _direct
    return asyncio.run(runner(regions, args.offers, args.force))


if __name__ == "__main__":
    raise SystemExit(main())

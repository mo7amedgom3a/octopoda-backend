"""Temporal workflow definitions (deterministic orchestration only)."""

from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

from app.modules.cost.workflows.activities import ingest_aws_offer

# AmazonEC2 is ~300 MB per region; the activity heartbeats every 20k rows.
OFFER_TIMEOUT = timedelta(hours=2)
HEARTBEAT_TIMEOUT = timedelta(minutes=5)
_RETRY = RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=30), backoff_coefficient=2.0)


@workflow.defn
class PricingIngestWorkflow:
    """Ingest every ``offers`` x ``regions`` pair, one activity each, sequentially.

    A pair that still fails after its retries is reported in ``failures``; the others go on, so
    one unavailable file never blocks a whole refresh. Unchanged files are skipped by the
    activity (it compares the published version with the last ingested one).
    """

    @workflow.run
    async def run(self, request: dict[str, Any]) -> dict[str, Any]:
        regions: list[str] = list(request.get("regions") or [])
        offers: list[str] = list(request.get("offers") or [])
        force = bool(request.get("force", False))
        results: list[dict[str, Any]] = []
        failures: list[dict[str, str]] = []
        for region in regions:
            for offer in offers:
                try:
                    result = await workflow.execute_activity(
                        ingest_aws_offer,
                        args=[offer, region, force],
                        start_to_close_timeout=OFFER_TIMEOUT,
                        heartbeat_timeout=HEARTBEAT_TIMEOUT,
                        retry_policy=_RETRY,
                    )
                    results.append(result)
                except ActivityError as exc:
                    failures.append({"offer": offer, "region": region, "error": str(exc.cause or exc)})
        return {"results": results, "failures": failures}


__all__ = ["PricingIngestWorkflow"]

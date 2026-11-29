"""Composition root of the cost module: router, pricing-ingest workflow and its schedule."""

from app.core.module_registry import ModuleSpec
from app.modules.cost.api.router import router
from app.modules.cost.workflows.activities import ingest_aws_offer
from app.modules.cost.workflows.schedule import ensure_pricing_schedule
from app.modules.cost.workflows.workflows import PricingIngestWorkflow

MODULE = ModuleSpec(
    name="cost",
    router=router,
    workflows=(PricingIngestWorkflow,),
    activities=(ingest_aws_offer,),
    worker_startup=(ensure_pricing_schedule,),
)

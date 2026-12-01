"""Composition root of the evidence module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.evidence.api.router import router
from app.modules.evidence.workflows.activities import (
    fail_run,
    ingest_run,
    prepare_run,
    run_local_commands,
)
from app.modules.evidence.workflows.workflows import ScanWorkflow

MODULE = ModuleSpec(
    name="evidence",
    router=router,
    workflows=(ScanWorkflow,),
    activities=(prepare_run, run_local_commands, ingest_run, fail_run),
)

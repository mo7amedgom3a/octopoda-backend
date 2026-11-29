"""Composition root of the terraform module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.terraform.api.router import router
from app.modules.terraform.workflows.activities import run_export, run_import
from app.modules.terraform.workflows.workflows import ExportModuleWorkflow, ImportPlanWorkflow

MODULE = ModuleSpec(
    name="terraform",
    router=router,
    workflows=(ImportPlanWorkflow, ExportModuleWorkflow),
    activities=(run_import, run_export),
)

"""Composition root of the execution module: router and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.execution.api.router import router
from app.modules.execution.workflows.activities import (
    create_scan_workspace,
    record_workspace_status,
)
from app.modules.execution.workflows.workflows import (
    SandboxRunWorkflow,
    WorkspaceLifecycleWorkflow,
)

MODULE = ModuleSpec(
    name="execution",
    router=router,
    workflows=(WorkspaceLifecycleWorkflow, SandboxRunWorkflow),
    activities=(record_workspace_status, create_scan_workspace),
)

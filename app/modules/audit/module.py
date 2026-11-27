"""Composition root of the audit module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.audit.api.router import router

MODULE = ModuleSpec(
    name="audit",
    router=router,
)

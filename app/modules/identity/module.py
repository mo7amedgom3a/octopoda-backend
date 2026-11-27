"""Composition root of the identity module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.identity.api.router import router

MODULE = ModuleSpec(
    name="identity",
    router=router,
)

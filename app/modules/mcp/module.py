"""Composition root of the mcp module: router, providers and workflow registration."""

from app.core.module_registry import ModuleSpec
from app.modules.mcp.api.router import router

MODULE = ModuleSpec(
    name="mcp",
    router=router,
)

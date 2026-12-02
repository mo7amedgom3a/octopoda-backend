"""Composition root of the agents module: router, durable runs and their worker hooks."""

from app.core.module_registry import ModuleSpec
from app.modules.agents.api.router import router
from app.modules.agents.workflows.activities import execute_run, expire_interrupt, ingest_knowledge
from app.modules.agents.workflows.startup import ensure_checkpointer, ensure_knowledge_schedule
from app.modules.agents.workflows.workflows import AgentRunWorkflow, KnowledgeIngestWorkflow

MODULE = ModuleSpec(
    name="agents",
    router=router,
    workflows=(AgentRunWorkflow, KnowledgeIngestWorkflow),
    activities=(execute_run, expire_interrupt, ingest_knowledge),
    worker_startup=(ensure_checkpointer, ensure_knowledge_schedule),
)

"""Stable Temporal names shared by more than one module.

Workflow and activity names are orchestration contracts: a module must be able to call another
module's workflow without importing its internals (the architecture contract only allows adapters
to import another module's ``ports.inbound``). Keeping the names here makes that coupling explicit
and testable instead of hiding a string in one workflow file.
"""

#: Ephemeral sandbox workflow owned by the ``execution`` module. ``evidence`` starts it as a child
#: workflow; the workflow provisions a scanner workspace, runs commands and destroys it.
SANDBOX_RUN_WORKFLOW = "SandboxRunWorkflow"

#: Bump when the child-workflow input changes shape; both sides assert it in contract tests.
SANDBOX_RUN_INPUT_VERSION = 1

#: The fixed scan profile a ``POST …/runs`` starts today (idempotency hashes it).
EVIDENCE_SCAN_PROFILE = "baseline"

__all__ = ["EVIDENCE_SCAN_PROFILE", "SANDBOX_RUN_INPUT_VERSION", "SANDBOX_RUN_WORKFLOW"]

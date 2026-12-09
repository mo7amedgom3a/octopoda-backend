"""The input of ``execution.SandboxRunWorkflow`` built from a scan plan (a cross-module contract).

Used by ``ScanWorkflow`` (as a child workflow) and by ``TemporalSandbox`` (started directly).
"""

from __future__ import annotations

from typing import Any

from app.core.temporal.contracts import SANDBOX_RUN_INPUT_VERSION


def sandbox_child_input(plan: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """The stable JSON shape consumed by ``execution.SandboxRunWorkflow`` (contract-tested)."""
    run_id = str(params["run_id"])
    return {
        "input_version": SANDBOX_RUN_INPUT_VERSION,
        "run_id": run_id,
        "org_id": plan["org_id"],
        "project_id": plan["project_id"],
        "user": params["actor"],
        "idempotency_key": f"scan-{run_id}",
        "ttl_seconds": int(params["ttl_seconds"]),
        # A planned agent draft needs the provider mirror (``workbench``) and room for the AWS
        # provider during plan (``medium``); every other scan is the scanner on ``small``.
        "image_key": "workbench" if plan.get("image_key") == "workbench" else "scanner",
        "profile": "medium" if plan.get("image_key") == "workbench" else "small",
        "files": plan["files"],
        "commands": plan["commands"],
        "execution_task_queue": params["execution_task_queue"],
    }


__all__ = ["sandbox_child_input"]

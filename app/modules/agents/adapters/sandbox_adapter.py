"""``SandboxBackend`` over terraform's ``DraftRenderPort`` and evidence's ``DraftVerifyPort``.

Render → verify in one sandbox pass; findings come back pinned to component ids (and handles, so a
model can name them). Nothing is stored: a draft is not a version.
"""

from __future__ import annotations

import difflib
import hashlib
from collections.abc import Awaitable, Callable, Sequence
from uuid import UUID

from app.core.errors import OctopodaError
from app.modules.agents.ports.outbound import JsonDict
from app.modules.evidence.ports.inbound import DraftVerifyPort, DraftVerifyRequest, SandboxViewPort
from app.modules.terraform.ports.inbound import DraftRenderPort, HclModuleDTO
from app.shared.authz import ActorContext

MAX_CONTENT_BYTES = 6_000


_BOILERPLATE = ("versions.tf", "providers.tf", "variables.tf", "outputs.tf")


def _content_rank(path: str) -> tuple[int, str]:
    name = path.rsplit("/", 1)[-1]
    if path == "main.tf":
        return (0, path)
    if name == "main.tf":
        return (1, path)
    if name in _BOILERPLATE:
        return (3, path)
    return (2, path)


def terraform_changes(before: dict[str, str], after: dict[str, str]) -> list[JsonDict]:
    """Per-file status and +/- line counts between two rendered module trees, sorted by path."""
    changes: list[JsonDict] = []
    for path in sorted(set(before) | set(after)):
        old, new = before.get(path), after.get(path)
        if old == new:
            continue
        old_lines = old.splitlines() if old is not None else []
        new_lines = new.splitlines() if new is not None else []
        added = removed = 0
        for line in difflib.unified_diff(old_lines, new_lines, lineterm="", n=0):
            if line.startswith(("+++", "---")):
                continue
            if line.startswith("+"):
                added += 1
            elif line.startswith("-"):
                removed += 1
        status = "added" if old is None else "removed" if new is None else "modified"
        changes.append({"path": path, "status": status, "added": added, "removed": removed})
    return changes


class SandboxVerifyBackend:
    def __init__(self, render: DraftRenderPort, verify: DraftVerifyPort | None) -> None:
        self._render = render
        self._verify = verify

    async def _module(
        self,
        org_id: UUID,
        architecture_id: UUID,
        proposal_id: UUID | None,
        ops: Sequence[JsonDict] | None = None,
    ) -> HclModuleDTO | JsonDict:
        try:
            module = await self._render.render_draft(
                org_id, architecture_id, proposal_id, ops=list(ops) if ops is not None else None
            )
        except OctopodaError as exc:
            return {"error": {"code": exc.code, "message": exc.message}}
        if module is None:
            message = (
                "The draft ops do not apply to the current head"
                if ops is not None
                else "Nothing to render (unknown proposal?)"
            )
            return {"error": {"code": "OCTO_AGENT_404_DRAFT", "message": message}}
        return module

    async def render(self, org_id: UUID, architecture_id: UUID, proposal_id: UUID | None) -> JsonDict:
        module = await self._module(org_id, architecture_id, proposal_id)
        if isinstance(module, dict):
            return module
        budget = MAX_CONTENT_BYTES
        content: dict[str, str] = {}
        # The root wiring (main.tf) first, then the module bodies; boilerplate last.
        for path, text in sorted(module.files.items(), key=lambda item: _content_rank(item[0])):
            if budget <= 0:
                break
            content[path] = text[:budget]
            budget -= len(text)
        return {
            "files": [
                {
                    "path": path,
                    "bytes": len(text.encode()),
                    "sha256": hashlib.sha256(text.encode()).hexdigest()[:16],
                }
                for path, text in module.files.items()
            ],
            "content": content,
            "bundleHash": module.bundle_hash,
            "components": module.components,
            "diagnostics": [
                {"level": item.level, "code": item.code, "message": item.message, "address": item.address}
                for item in module.diagnostics[:30]
            ],
            "addresses": sorted(module.addresses)[:100],
        }

    async def changes(self, org_id: UUID, architecture_id: UUID, proposal_id: UUID) -> JsonDict:
        head = await self._module(org_id, architecture_id, None)
        if isinstance(head, dict):
            return head
        proposed = await self._module(org_id, architecture_id, proposal_id)
        if isinstance(proposed, dict):
            return proposed
        return {"changes": terraform_changes(head.files, proposed.files), "files": len(proposed.files)}

    async def verify(
        self,
        actor: ActorContext,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        proposal_id: UUID | None,
        *,
        scan: bool,
        run_id: UUID | None = None,
        on_started: Callable[[], Awaitable[None]] | None = None,
        ops: Sequence[JsonDict] | None = None,
        plan: bool = False,
    ) -> JsonDict:
        if self._verify is None:
            return {"error": {"code": "OCTO_AGENT_503_SANDBOX", "message": "The sandbox is not configured"}}
        module = await self._module(org_id, architecture_id, proposal_id, ops)
        if isinstance(module, dict):
            return module
        if on_started is not None:
            await on_started()
        outcome = await self._verify.verify(
            DraftVerifyRequest(
                org_id=org_id,
                project_id=project_id,
                architecture_id=architecture_id,
                requested_by=actor.actor,
                files=dict(module.files),
                addresses={address: str(component) for address, component in module.addresses.items()},
                scan=scan,
                plan=plan,
                validate=not scan or plan,  # a scan is Checkov on the HCL; validation is the test's job
                run_id=run_id,
            )
        )
        if outcome.error is not None:
            return {"error": dict(outcome.error), "logTail": outcome.log}
        handles = {
            # `module.compute.aws_lambda_function.api` (or flat `aws_lambda_function.api`) → `api`
            str(component): address.rsplit(".", 1)[-1]
            for address, component in module.addresses.items()
        }
        return {
            "ok": outcome.ok,
            "steps": list(outcome.steps),
            "diagnostics": list(outcome.diagnostics),
            "findings": [
                {**item, "handle": handles.get(str(item.get("componentId")))} for item in outcome.findings
            ],
            "renderDiagnostics": len(module.diagnostics),
            **({"plan": dict(outcome.plan)} if outcome.plan is not None else {}),
            "files": len(module.files),
            "logTail": outcome.log,
        }


class SandboxTerminalAdapter:
    """``SandboxTerminalBackend`` over evidence's ``SandboxViewPort``."""

    def __init__(self, port: SandboxViewPort) -> None:
        self._port = port

    def view_ticket(self, actor: ActorContext, org_id: UUID, run_id: UUID) -> JsonDict:
        ticket = self._port.issue_view(actor, org_id=org_id, run_id=run_id)
        return {
            "ticket": ticket.ticket,
            "workspaceId": ticket.workspace_id,
            "path": ticket.path,
            "url": ticket.url,
            "protocol": ticket.protocol,
            "expiresAt": ticket.expires_at,
            "ttlSeconds": ticket.ttl_seconds,
        }


__all__ = ["SandboxTerminalAdapter", "SandboxVerifyBackend"]

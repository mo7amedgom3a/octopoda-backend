"""``SandboxBackend`` over terraform's ``DraftRenderPort`` and evidence's ``DraftVerifyPort``.

Render → verify in one sandbox pass; findings come back pinned to component ids (and handles, so a
model can name them). Nothing is stored: a draft is not a version.
"""

from __future__ import annotations

import hashlib
from uuid import UUID

from app.core.errors import OctopodaError
from app.modules.agents.ports.outbound import JsonDict
from app.modules.evidence.ports.inbound import DraftVerifyPort, DraftVerifyRequest
from app.modules.terraform.ports.inbound import DraftRenderPort, HclModuleDTO
from app.shared.authz import ActorContext

MAX_CONTENT_BYTES = 6_000


class SandboxVerifyBackend:
    def __init__(self, render: DraftRenderPort, verify: DraftVerifyPort | None) -> None:
        self._render = render
        self._verify = verify

    async def _module(
        self, org_id: UUID, architecture_id: UUID, proposal_id: UUID | None
    ) -> HclModuleDTO | JsonDict:
        try:
            module = await self._render.render_draft(org_id, architecture_id, proposal_id)
        except OctopodaError as exc:
            return {"error": {"code": exc.code, "message": exc.message}}
        if module is None:
            return {
                "error": {"code": "OCTO_AGENT_404_DRAFT", "message": "Nothing to render (unknown proposal?)"}
            }
        return module

    async def render(self, org_id: UUID, architecture_id: UUID, proposal_id: UUID | None) -> JsonDict:
        module = await self._module(org_id, architecture_id, proposal_id)
        if isinstance(module, dict):
            return module
        budget = MAX_CONTENT_BYTES
        content: dict[str, str] = {}
        for path, text in module.files.items():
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

    async def verify(
        self,
        actor: ActorContext,
        org_id: UUID,
        project_id: UUID,
        architecture_id: UUID,
        proposal_id: UUID | None,
        *,
        scan: bool,
    ) -> JsonDict:
        if self._verify is None:
            return {"error": {"code": "OCTO_AGENT_503_SANDBOX", "message": "The sandbox is not configured"}}
        module = await self._module(org_id, architecture_id, proposal_id)
        if isinstance(module, dict):
            return module
        outcome = await self._verify.verify(
            DraftVerifyRequest(
                org_id=org_id,
                project_id=project_id,
                architecture_id=architecture_id,
                requested_by=actor.actor,
                files=dict(module.files),
                addresses={address: str(component) for address, component in module.addresses.items()},
                scan=scan,
            )
        )
        if outcome.error is not None:
            return {"error": dict(outcome.error)}
        handles = {
            str(component): address.split(".", 1)[-1] for address, component in module.addresses.items()
        }
        return {
            "ok": outcome.ok,
            "steps": list(outcome.steps),
            "diagnostics": list(outcome.diagnostics),
            "findings": [
                {**item, "handle": handles.get(str(item.get("componentId")))} for item in outcome.findings
            ],
            "renderDiagnostics": len(module.diagnostics),
        }


__all__ = ["SandboxVerifyBackend"]

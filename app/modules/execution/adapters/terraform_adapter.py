"""``TerraformSource`` over the terraform module's render ports (version or draft)."""

from uuid import UUID

from app.core.ids import IdPrefix, encode
from app.modules.execution.ports.outbound import RenderedTerraform
from app.modules.terraform.ports.inbound import DraftRenderPort, HclModuleDTO, TerraformPort


class TerraformSourceAdapter:
    def __init__(self, versions: TerraformPort, drafts: DraftRenderPort) -> None:
        self._versions = versions
        self._drafts = drafts

    async def render(
        self,
        org_id: UUID,
        architecture_id: UUID,
        *,
        version_id: UUID | None = None,
        proposal_id: UUID | None = None,
    ) -> RenderedTerraform | None:
        module: HclModuleDTO | None
        if version_id is not None:
            module = await self._versions.render(org_id, architecture_id, version_id)
            label = f"version {module.seq}" if module else ""
        elif proposal_id is not None:
            module = await self._drafts.render_draft(org_id, architecture_id, proposal_id)
            label = f"proposal {encode(IdPrefix.PROPOSAL, proposal_id)}"
        else:
            module = await self._drafts.render_draft(org_id, architecture_id, None)
            label = "the live head"
        if module is None:
            return None
        return RenderedTerraform(files=dict(module.files), label=label, diagnostics=len(module.diagnostics))


__all__ = ["TerraformSourceAdapter"]

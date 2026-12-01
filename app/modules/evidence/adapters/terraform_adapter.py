"""``HclRenderer`` over the terraform module's inbound port.

Only the render facade is used: no job, no artifact, no HTTP. A missing version raises inside the
terraform port; evidence treats it as "not found" instead of failing the run with a 500.
"""

from uuid import UUID

from app.core.errors import NotFoundError
from app.modules.evidence.ports.outbound import RenderedModule
from app.modules.terraform.ports.inbound import TerraformPort


class TerraformRenderer:
    def __init__(self, terraform: TerraformPort) -> None:
        self._terraform = terraform

    async def render(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> RenderedModule | None:
        try:
            module = await self._terraform.render(org_id, architecture_id, version_id)
        except NotFoundError:
            return None
        if module is None:
            return None
        return RenderedModule(
            files=dict(module.files),
            addresses=dict(module.addresses),
            diagnostics=tuple(f"{item.code}: {item.message}" for item in module.diagnostics),
        )


__all__ = ["TerraformRenderer"]

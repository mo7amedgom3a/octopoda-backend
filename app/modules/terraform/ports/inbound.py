"""Public contract of this module: the render facade + DTOs other modules may import.

``evidence`` calls :meth:`TerraformPort.render` to get HCL bytes for a scan; it never touches the
terraform tables or the job runner.
"""

from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class HclDiagnosticDTO:
    level: str  # 'warning' | 'error'
    code: str
    message: str
    address: str | None = None
    file: str | None = None
    line: int | None = None


@dataclass(frozen=True, slots=True)
class HclModuleDTO:
    version_id: UUID
    seq: int
    files: dict[str, str]
    bundle_hash: str
    components: int
    diagnostics: list[HclDiagnosticDTO] = field(default_factory=list)


class TerraformPort(Protocol):
    """Render a version to deterministic HCL (no job, no artifact, no HTTP)."""

    async def render(
        self,
        org_id: UUID,
        architecture_id: UUID,
        version_id: UUID,
        *,
        target: str = "terraform",
    ) -> HclModuleDTO | None: ...

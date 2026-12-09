"""``GitExportPort``: what the two-way git sync needs from Terraform.

* ``render_version`` — a version as the module tree the platform pushes to the managed folder
  (root + ``modules/<domain>/``), shaped by the approved generation plan when one is in force.
* ``baseline`` — the merge base stored with an export: the rendered address → component map,
  every address the export declared (glue included), and the values the importer reads back
  from the export's own plan. The next reconcile only treats differences from it as edits.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from app.modules.terraform.application.exporter import TerraformExporter
from app.modules.terraform.application.importer import build_import
from app.modules.terraform.application.plans import TerraformPlanService
from app.modules.terraform.application.reconcile import export_baseline
from app.modules.terraform.application.sanitizer import sanitize_plan
from app.modules.terraform.ports.inbound import HclModuleDTO
from app.modules.terraform.ports.outbound import CatalogKinds


class GitExportService:
    def __init__(
        self,
        exporter: TerraformExporter,
        kinds: CatalogKinds,
        plans: TerraformPlanService | None = None,
    ) -> None:
        self._exporter = exporter
        self._kinds = kinds
        self._plans = plans

    async def render_version(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID, *, managed_root: str
    ) -> HclModuleDTO | None:
        """Only what the managed folder owns; ``None`` when the version holds nothing for it."""
        spec = await self._plans.approved_spec(org_id, architecture_id) if self._plans is not None else None
        return await self._exporter.render(
            org_id, architecture_id, version_id, layout="modules", spec=spec, managed_root=managed_root
        )

    async def baseline(
        self,
        plan_document: Mapping[str, Any] | None,
        addresses: Mapping[str, UUID],
        files: Mapping[str, str],
    ) -> dict[str, Any]:
        imported = None
        if plan_document is not None:
            sanitized = sanitize_plan(dict(plan_document))
            if sanitized.leak is None:
                types = {
                    str(change.get("type"))
                    for change in sanitized.document.get("resource_changes") or []
                    if isinstance(change, dict) and change.get("type")
                }
                rules = await self._kinds.many(types)
                imported = build_import(sanitized.document, rules, redacted=sanitized.redacted)
        return export_baseline(addresses, files, imported).to_dict()


__all__ = ["GitExportService"]

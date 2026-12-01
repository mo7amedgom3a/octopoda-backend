"""ORM <-> domain mappers for evidence. Use ``to_entity(Entity, row)`` / ``to_row(entity, Row)``."""

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.evidence.domain import entities as e
from app.modules.evidence.infrastructure import models as m

ROW_FOR: dict[type, type] = {
    e.Run: m.RunRow,
    e.RunStep: m.RunStepRow,
    e.Evidence: m.EvidenceRow,
    e.EvidenceTarget: m.EvidenceTargetRow,
    e.Finding: m.FindingRow,
    e.FindingWaiver: m.FindingWaiverRow,
    e.CostEstimate: m.CostEstimateRow,
    e.CostLine: m.CostLineRow,
    e.ScanPolicy: m.ScanPolicyRow,
    e.VersionWatch: m.VersionWatchRow,
}

__all__ = ["ROW_FOR", "to_entity", "to_row", "to_values"]

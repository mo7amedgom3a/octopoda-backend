"""ORM <-> domain mappers for git_integration. Use ``to_entity`` / ``to_row``."""

from app.core.db.mapping import to_entity, to_row, to_values
from app.modules.git_integration.domain import entities as e
from app.modules.git_integration.infrastructure import models as m

ROW_FOR: dict[type, type] = {
    e.Installation: m.InstallationRow,
    e.Repository: m.RepositoryRow,
    e.WebhookDelivery: m.WebhookDeliveryRow,
    e.CiSync: m.CiSyncRow,
    e.PullRequest: m.PullRequestRow,
    e.PrComment: m.PrCommentRow,
    e.SyncLink: m.SyncLinkRow,
    e.Onboarding: m.OnboardingRow,
}

__all__ = ["ROW_FOR", "to_entity", "to_row", "to_values"]

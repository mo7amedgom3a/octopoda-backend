"""SQL implementation of the git store (installations, repositories, ci_syncs)."""

from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db.mapping import to_entity, to_row, to_values
from app.core.events import outbox
from app.core.events.models import OutboxEvent
from app.modules.git_integration.domain.entities import (
    CiSync,
    Installation,
    Onboarding,
    PrComment,
    PullRequest,
    Repository,
    SyncLink,
    WebhookDelivery,
)
from app.modules.git_integration.infrastructure.models import (
    CiSyncRow,
    InstallationRow,
    OnboardingRow,
    PrCommentRow,
    PullRequestRow,
    RepositoryRow,
    SyncLinkRow,
    WebhookDeliveryRow,
)
from app.shared.clock import utcnow
from app.shared.pagination import CursorKey


class SqlGitStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # -- installations ---------------------------------------------------------------------------

    async def get_installation(self, org_id: UUID, installation_id: UUID) -> Installation | None:
        row = await self._session.scalar(
            sa.select(InstallationRow).where(
                InstallationRow.org_id == org_id, InstallationRow.id == installation_id
            )
        )
        return to_entity(Installation, row) if row is not None else None

    async def get_installation_by_external(
        self, org_id: UUID, provider: str, external_id: str
    ) -> Installation | None:
        row = await self._session.scalar(
            sa.select(InstallationRow).where(
                InstallationRow.org_id == org_id,
                InstallationRow.provider == provider,
                InstallationRow.external_id == external_id,
            )
        )
        return to_entity(Installation, row) if row is not None else None

    async def find_installation_by_external(self, provider: str, external_id: str) -> Installation | None:
        row = await self._session.scalar(
            sa.select(InstallationRow).where(
                InstallationRow.provider == provider,
                InstallationRow.external_id == external_id,
            )
        )
        return to_entity(Installation, row) if row is not None else None

    async def list_installations(self, org_id: UUID) -> list[Installation]:
        rows = await self._session.scalars(
            sa.select(InstallationRow)
            .where(InstallationRow.org_id == org_id)
            .order_by(InstallationRow.created_at.desc())
        )
        return [to_entity(Installation, row) for row in rows.all()]

    async def upsert_installation(self, installation: Installation) -> Installation:
        existing = await self._session.scalar(
            sa.select(InstallationRow).where(InstallationRow.id == installation.id)
        )
        if existing is None:
            self._session.add(to_row(installation, InstallationRow))
        else:
            await self._session.execute(
                sa.update(InstallationRow)
                .where(InstallationRow.id == installation.id)
                .values(to_values(installation, InstallationRow))
            )
        await self._session.flush()
        return installation

    # -- repository bindings ---------------------------------------------------------------------

    async def binding_for_architecture(self, org_id: UUID, architecture_id: UUID) -> Repository | None:
        row = await self._session.scalar(
            sa.select(RepositoryRow)
            .where(
                RepositoryRow.org_id == org_id,
                RepositoryRow.architecture_id == architecture_id,
                RepositoryRow.disconnected_at.is_(None),
            )
            .order_by(RepositoryRow.created_at.desc())
            .limit(1)
        )
        return to_entity(Repository, row) if row is not None else None

    async def get_repository(self, org_id: UUID, repository_id: UUID) -> Repository | None:
        row = await self._session.scalar(
            sa.select(RepositoryRow).where(RepositoryRow.org_id == org_id, RepositoryRow.id == repository_id)
        )
        return to_entity(Repository, row) if row is not None else None

    async def find_repository(
        self, project_id: UUID, provider: str, full_name: str, root_path: str
    ) -> Repository | None:
        row = await self._session.scalar(
            sa.select(RepositoryRow).where(
                RepositoryRow.project_id == project_id,
                RepositoryRow.provider == provider,
                RepositoryRow.full_name == full_name,
                RepositoryRow.root_path == root_path,
            )
        )
        return to_entity(Repository, row) if row is not None else None

    async def bindings_for_full_name(
        self, provider: str, full_name: str, *, active_only: bool = True
    ) -> list[Repository]:
        stmt = sa.select(RepositoryRow).where(
            RepositoryRow.provider == provider, RepositoryRow.full_name == full_name
        )
        if active_only:
            stmt = stmt.where(RepositoryRow.disconnected_at.is_(None))
        rows = await self._session.scalars(stmt.order_by(RepositoryRow.created_at.asc()))
        return [to_entity(Repository, row) for row in rows.all()]

    async def repositories_for_installation(self, org_id: UUID, installation_id: UUID) -> list[Repository]:
        rows = await self._session.scalars(
            sa.select(RepositoryRow).where(
                RepositoryRow.org_id == org_id,
                RepositoryRow.installation_id == installation_id,
                RepositoryRow.disconnected_at.is_(None),
            )
        )
        return [to_entity(Repository, row) for row in rows.all()]

    async def insert_repository(self, repository: Repository) -> None:
        self._session.add(to_row(repository, RepositoryRow))
        await self._session.flush()

    async def update_repository(self, repository: Repository) -> None:
        await self._session.execute(
            sa.update(RepositoryRow)
            .where(RepositoryRow.id == repository.id)
            .values(to_values(repository, RepositoryRow))
        )

    # -- syncs -----------------------------------------------------------------------------------

    async def insert_sync(self, sync: CiSync) -> None:
        self._session.add(to_row(sync, CiSyncRow))
        await self._session.flush()

    async def update_sync(self, sync: CiSync) -> None:
        await self._session.execute(
            sa.update(CiSyncRow).where(CiSyncRow.id == sync.id).values(to_values(sync, CiSyncRow))
        )

    async def get_sync(self, sync_id: UUID) -> CiSync | None:
        row = await self._session.scalar(sa.select(CiSyncRow).where(CiSyncRow.id == sync_id))
        return to_entity(CiSync, row) if row is not None else None

    async def list_syncs(
        self, org_id: UUID, repository_id: UUID, *, after: CursorKey | None, limit: int
    ) -> list[CiSync]:
        stmt = sa.select(CiSyncRow).where(
            CiSyncRow.org_id == org_id, CiSyncRow.repository_id == repository_id
        )
        if after is not None:
            stmt = stmt.where(sa.tuple_(CiSyncRow.created_at, CiSyncRow.id) < sa.tuple_(after[0], after[1]))
        stmt = stmt.order_by(CiSyncRow.created_at.desc(), CiSyncRow.id.desc()).limit(limit)
        return [to_entity(CiSync, row) for row in (await self._session.scalars(stmt)).all()]

    async def recent_sync(
        self, org_id: UUID, repository_id: UUID, commit_sha: str, *, since: datetime
    ) -> CiSync | None:
        """A sync of this exact commit started after ``since`` — a duplicate delivery's twin."""
        row = await self._session.scalar(
            sa.select(CiSyncRow)
            .where(
                CiSyncRow.org_id == org_id,
                CiSyncRow.repository_id == repository_id,
                CiSyncRow.commit_sha == commit_sha,
                CiSyncRow.created_at >= since,
            )
            .order_by(CiSyncRow.created_at.desc())
            .limit(1)
        )
        return to_entity(CiSync, row) if row is not None else None

    # -- webhook deliveries ----------------------------------------------------------------------

    async def insert_delivery(self, delivery: WebhookDelivery) -> bool:
        try:
            async with self._session.begin_nested():
                self._session.add(to_row(delivery, WebhookDeliveryRow))
            return True
        except IntegrityError:
            return False  # a replay: the provider delivery id is unique

    async def update_delivery(self, delivery: WebhookDelivery) -> None:
        await self._session.execute(
            sa.update(WebhookDeliveryRow)
            .where(WebhookDeliveryRow.id == delivery.id)
            .values(to_values(delivery, WebhookDeliveryRow))
        )

    async def get_delivery(self, provider: str, delivery_id: str) -> WebhookDelivery | None:
        row = await self._session.scalar(
            sa.select(WebhookDeliveryRow).where(
                WebhookDeliveryRow.provider == provider,
                WebhookDeliveryRow.delivery_id == delivery_id,
            )
        )
        return to_entity(WebhookDelivery, row) if row is not None else None

    async def disconnect_repositories(
        self, provider: str, installation_ref: str, full_names: list[str]
    ) -> int:
        """A repository removed from the App's scope stops syncing (history is kept)."""
        if not full_names:
            return 0
        result = await self._session.execute(
            sa.update(RepositoryRow)
            .where(
                RepositoryRow.provider == provider,
                RepositoryRow.installation_ref == installation_ref,
                RepositoryRow.full_name.in_(full_names),
                RepositoryRow.disconnected_at.is_(None),
            )
            .values(disconnected_at=utcnow(), updated_at=utcnow())
        )
        return int(getattr(result, "rowcount", 0) or 0)

    # -- pull requests and comments --------------------------------------------------------------

    async def find_pull_request(self, org_id: UUID, repository_id: UUID, number: int) -> PullRequest | None:
        row = await self._session.scalar(
            sa.select(PullRequestRow).where(
                PullRequestRow.org_id == org_id,
                PullRequestRow.repository_id == repository_id,
                PullRequestRow.number == number,
            )
        )
        return to_entity(PullRequest, row) if row is not None else None

    async def pull_request_for_branch(self, repository_id: UUID, branch: str) -> PullRequest | None:
        """The newest PR Octopoda opened from ``branch`` (the rolling sync PR)."""
        row = await self._session.scalar(
            sa.select(PullRequestRow)
            .where(PullRequestRow.repository_id == repository_id, PullRequestRow.branch == branch)
            .order_by(PullRequestRow.created_at.desc())
            .limit(1)
        )
        return to_entity(PullRequest, row) if row is not None else None

    async def insert_pull_request(self, pull_request: PullRequest) -> None:
        self._session.add(to_row(pull_request, PullRequestRow))
        await self._session.flush()

    async def update_pull_request(self, pull_request: PullRequest) -> None:
        await self._session.execute(
            sa.update(PullRequestRow)
            .where(PullRequestRow.id == pull_request.id)
            .values(to_values(pull_request, PullRequestRow))
        )

    async def list_pull_requests(self, org_id: UUID, repository_id: UUID) -> list[PullRequest]:
        rows = await self._session.scalars(
            sa.select(PullRequestRow)
            .where(PullRequestRow.org_id == org_id, PullRequestRow.repository_id == repository_id)
            .order_by(PullRequestRow.created_at.desc())
        )
        return [to_entity(PullRequest, row) for row in rows.all()]

    async def pull_requests_for_org(
        self, org_id: UUID, *, project_ids: list[UUID] | None, limit: int
    ) -> list[tuple[PullRequest, Repository]]:
        stmt = (
            sa.select(PullRequestRow, RepositoryRow)
            .join(RepositoryRow, RepositoryRow.id == PullRequestRow.repository_id)
            .where(PullRequestRow.org_id == org_id)
            .order_by(PullRequestRow.created_at.desc())
            .limit(limit)
        )
        if project_ids is not None:
            stmt = stmt.where(RepositoryRow.project_id.in_(project_ids))
        rows = (await self._session.execute(stmt)).all()
        return [
            (to_entity(PullRequest, pull), to_entity(Repository, repository)) for pull, repository in rows
        ]

    async def comment_for(self, repository_id: UUID, pr_number: int) -> PrComment | None:
        row = await self._session.scalar(
            sa.select(PrCommentRow).where(
                PrCommentRow.repository_id == repository_id, PrCommentRow.pr_number == pr_number
            )
        )
        return to_entity(PrComment, row) if row is not None else None

    async def insert_comment(self, comment: PrComment) -> None:
        self._session.add(to_row(comment, PrCommentRow))
        await self._session.flush()

    async def update_comment(self, comment: PrComment) -> None:
        await self._session.execute(
            sa.update(PrCommentRow)
            .where(PrCommentRow.id == comment.id)
            .values(to_values(comment, PrCommentRow))
        )

    # -- two-way sync: ledger, export candidates, onboardings -----------------------------------

    async def insert_link(self, link: SyncLink) -> bool:
        """Record a version ↔ commit link; ``False`` when that direction is already linked."""
        try:
            async with self._session.begin_nested():
                self._session.add(to_row(link, SyncLinkRow))
            return True
        except IntegrityError:
            return False

    async def links_for_architecture(
        self, org_id: UUID, architecture_id: UUID, *, limit: int = 100
    ) -> list[SyncLink]:
        rows = await self._session.scalars(
            sa.select(SyncLinkRow)
            .where(SyncLinkRow.org_id == org_id, SyncLinkRow.architecture_id == architecture_id)
            .order_by(SyncLinkRow.created_at.desc())
            .limit(limit)
        )
        return [to_entity(SyncLink, row) for row in rows]

    async def link_for_commit(self, repository_id: UUID, commit_sha: str) -> SyncLink | None:
        row = await self._session.scalar(
            sa.select(SyncLinkRow)
            .where(SyncLinkRow.repository_id == repository_id, SyncLinkRow.commit_sha == commit_sha)
            .order_by(SyncLinkRow.created_at.desc())
            .limit(1)
        )
        return to_entity(SyncLink, row) if row is not None else None

    async def export_candidates(self, *, limit: int = 50) -> list[Repository]:
        """Active bound repositories that push (the export sweeper filters by head version)."""
        rows = await self._session.scalars(
            sa.select(RepositoryRow)
            .where(
                RepositoryRow.architecture_id.is_not(None),
                RepositoryRow.disconnected_at.is_(None),
                sa.or_(RepositoryRow.auto_push.is_(None), RepositoryRow.auto_push.is_(True)),
            )
            .order_by(RepositoryRow.updated_at.asc())
            .limit(limit)
        )
        return [to_entity(Repository, row) for row in rows]

    async def lock_repository(self, repository_id: UUID) -> bool:
        """A transaction-scoped advisory lock: one export/apply per binding at a time."""
        key = repository_id.int & 0x7FFF_FFFF_FFFF_FFFF
        return bool(await self._session.scalar(sa.select(sa.func.pg_try_advisory_xact_lock(key))))

    async def insert_onboarding(self, onboarding: Onboarding) -> Onboarding:
        """Insert, or return the row an earlier request with the same idempotency key created."""
        if onboarding.idempotency_key:
            existing = await self.onboarding_by_key(onboarding.org_id, onboarding.idempotency_key)
            if existing is not None:
                return existing
        try:
            async with self._session.begin_nested():
                self._session.add(to_row(onboarding, OnboardingRow))
        except IntegrityError:
            existing = await self.onboarding_by_key(onboarding.org_id, onboarding.idempotency_key or "")
            if existing is not None:
                return existing
            raise
        return onboarding

    async def onboarding_by_key(self, org_id: UUID, key: str) -> Onboarding | None:
        row = await self._session.scalar(
            sa.select(OnboardingRow).where(
                OnboardingRow.org_id == org_id, OnboardingRow.idempotency_key == key
            )
        )
        return to_entity(Onboarding, row) if row is not None else None

    async def get_onboarding(self, onboarding_id: UUID) -> Onboarding | None:
        row = await self._session.get(OnboardingRow, onboarding_id)
        return to_entity(Onboarding, row) if row is not None else None

    async def latest_onboarding(self, org_id: UUID, architecture_id: UUID) -> Onboarding | None:
        row = await self._session.scalar(
            sa.select(OnboardingRow)
            .where(OnboardingRow.org_id == org_id, OnboardingRow.architecture_id == architecture_id)
            .order_by(OnboardingRow.created_at.desc())
            .limit(1)
        )
        return to_entity(Onboarding, row) if row is not None else None

    async def onboarding_for_run(self, agent_run_id: UUID) -> Onboarding | None:
        row = await self._session.scalar(
            sa.select(OnboardingRow).where(OnboardingRow.agent_run_id == agent_run_id).limit(1)
        )
        return to_entity(Onboarding, row) if row is not None else None

    async def update_onboarding(self, onboarding: Onboarding) -> None:
        onboarding.updated_at = utcnow()
        await self._session.execute(
            sa.update(OnboardingRow)
            .where(OnboardingRow.id == onboarding.id)
            .values(to_values(onboarding, OnboardingRow))
        )

    # -- events ----------------------------------------------------------------------------------

    async def write_event(
        self,
        org_id: UUID,
        event_type: str,
        sync_id: UUID,
        architecture_id: UUID | None,
        payload: dict[str, Any],
    ) -> None:
        await outbox.write(
            self._session,
            OutboxEvent(
                org_id=org_id,
                event_type=event_type,
                aggregate_type="git_sync",
                aggregate_id=sync_id,
                architecture_id=architecture_id,
                payload=payload,
            ),
        )


__all__ = ["SqlGitStore"]

"""Repository ports for git integration."""

from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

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
from app.shared.pagination import CursorKey


class GitStore(Protocol):
    # -- installations ---------------------------------------------------------------------------
    async def get_installation(self, org_id: UUID, installation_id: UUID) -> Installation | None: ...

    async def get_installation_by_external(
        self, org_id: UUID, provider: str, external_id: str
    ) -> Installation | None: ...

    async def find_installation_by_external(self, provider: str, external_id: str) -> Installation | None: ...

    async def list_installations(self, org_id: UUID) -> list[Installation]: ...

    async def upsert_installation(self, installation: Installation) -> Installation: ...

    # -- repository bindings ---------------------------------------------------------------------
    async def binding_for_architecture(self, org_id: UUID, architecture_id: UUID) -> Repository | None: ...

    async def get_repository(self, org_id: UUID, repository_id: UUID) -> Repository | None: ...

    async def find_repository(
        self, project_id: UUID, provider: str, full_name: str, root_path: str
    ) -> Repository | None: ...

    async def bindings_for_full_name(
        self, provider: str, full_name: str, *, active_only: bool = True
    ) -> list[Repository]: ...

    async def repositories_for_installation(
        self, org_id: UUID, installation_id: UUID
    ) -> list[Repository]: ...

    async def insert_repository(self, repository: Repository) -> None: ...

    async def update_repository(self, repository: Repository) -> None: ...

    # -- syncs -----------------------------------------------------------------------------------
    async def insert_sync(self, sync: CiSync) -> None: ...

    async def update_sync(self, sync: CiSync) -> None: ...

    async def get_sync(self, sync_id: UUID) -> CiSync | None: ...

    async def list_syncs(
        self, org_id: UUID, repository_id: UUID, *, after: CursorKey | None, limit: int
    ) -> list[CiSync]: ...

    async def recent_sync(
        self, org_id: UUID, repository_id: UUID, commit_sha: str, *, since: datetime
    ) -> CiSync | None: ...

    # -- webhook deliveries ----------------------------------------------------------------------
    async def insert_delivery(self, delivery: WebhookDelivery) -> bool:
        """``False`` when this provider delivery id was already stored (a replay)."""
        ...

    async def update_delivery(self, delivery: WebhookDelivery) -> None: ...

    async def get_delivery(self, provider: str, delivery_id: str) -> WebhookDelivery | None: ...

    async def disconnect_repositories(
        self, provider: str, installation_ref: str, full_names: list[str]
    ) -> int: ...

    # -- pull requests and comments --------------------------------------------------------------
    async def find_pull_request(
        self, org_id: UUID, repository_id: UUID, number: int
    ) -> PullRequest | None: ...

    async def pull_request_for_branch(self, repository_id: UUID, branch: str) -> PullRequest | None: ...

    async def insert_pull_request(self, pull_request: PullRequest) -> None: ...

    async def update_pull_request(self, pull_request: PullRequest) -> None: ...

    async def list_pull_requests(self, org_id: UUID, repository_id: UUID) -> list[PullRequest]: ...

    async def pull_requests_for_org(
        self, org_id: UUID, *, project_ids: list[UUID] | None, limit: int
    ) -> list[tuple[PullRequest, Repository]]: ...

    async def comment_for(self, repository_id: UUID, pr_number: int) -> PrComment | None: ...

    async def insert_comment(self, comment: PrComment) -> None: ...

    async def update_comment(self, comment: PrComment) -> None: ...

    # -- events ----------------------------------------------------------------------------------
    # two-way sync (migration 0018)
    async def insert_link(self, link: SyncLink) -> bool: ...

    async def links_for_architecture(
        self, org_id: UUID, architecture_id: UUID, *, limit: int = 100
    ) -> list[SyncLink]: ...

    async def link_for_commit(self, repository_id: UUID, commit_sha: str) -> SyncLink | None: ...

    async def export_candidates(self, *, limit: int = 50) -> list[Repository]: ...

    async def lock_repository(self, repository_id: UUID) -> bool: ...

    async def insert_onboarding(self, onboarding: Onboarding) -> Onboarding: ...

    async def onboarding_by_key(self, org_id: UUID, key: str) -> Onboarding | None: ...

    async def get_onboarding(self, onboarding_id: UUID) -> Onboarding | None: ...

    async def latest_onboarding(self, org_id: UUID, architecture_id: UUID) -> Onboarding | None: ...

    async def onboarding_for_run(self, agent_run_id: UUID) -> Onboarding | None: ...

    async def update_onboarding(self, onboarding: Onboarding) -> None: ...

    async def write_event(
        self,
        org_id: UUID,
        event_type: str,
        sync_id: UUID,
        architecture_id: UUID | None,
        payload: dict[str, Any],
    ) -> None: ...


__all__ = ["GitStore"]

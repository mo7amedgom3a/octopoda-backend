"""Git integration use cases: bind a repository, start/read syncs, render the PR comment."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import idempotency as keys
from app.core.errors import ConflictError, OctopodaError
from app.core.ids import IdPrefix, decode, encode
from app.modules.git_integration.application import policy
from app.modules.git_integration.application.runner import (
    RepoSyncRunner,
    public_sync_id,
    start_in_process,
    sync_attempt_key,
)
from app.modules.git_integration.domain.entities import CiSync, Repository
from app.modules.git_integration.domain.report import render_comment
from app.modules.git_integration.domain.repositories import GitStore
from app.modules.git_integration.domain.value_objects import GitProvider
from app.modules.git_integration.ports.outbound import RepoSource
from app.shared.audit import AuditAction, AuditEntry, AuditTrail
from app.shared.authz import ActorContext
from app.shared.clock import utcnow
from app.shared.pagination import CursorKey, clamp_limit, decode_cursor, encode_cursor
from app.shared.sync import SyncComponent, SyncReporter, SyncStart

MAX_IDEMPOTENCY_KEY = 255


class InvalidGitRequestError(OctopodaError):
    status_code = 422
    code = policy.ERROR_INVALID


@dataclass(frozen=True, slots=True)
class ArchitectureRef:
    """Tenant facts for one architecture, resolved by the route (no projects import)."""

    org_id: UUID
    project_id: UUID
    architecture_id: UUID
    slug: str


@dataclass(frozen=True, slots=True)
class SyncPage:
    data: tuple[CiSync, ...]
    next_cursor: str | None


class GitService:
    def __init__(
        self,
        session: AsyncSession,
        store: GitStore,
        *,
        sources: dict[str, RepoSource],
        runner: RepoSyncRunner,
        audit: AuditTrail,
        sync: SyncReporter,
    ) -> None:
        self._session = session
        self._store = store
        self._sources = sources
        self._runner = runner
        self._audit = audit
        self._sync = sync

    # -- sources ----------------------------------------------------------------------------------

    def available(self) -> dict[str, list[str]]:
        return {provider: source.repositories() for provider, source in self._sources.items()}

    # -- binding ----------------------------------------------------------------------------------

    async def connect(
        self,
        actor: ActorContext,
        scope: ArchitectureRef,
        *,
        provider: str,
        full_name: str,
        branch: str,
        root_path: str,
    ) -> Repository:
        policy.require_admin(actor)
        source = self._sources.get(provider)
        if source is None:
            raise InvalidGitRequestError(
                f"Unsupported provider {provider!r}", details={"providers": sorted(self._sources)}
            )
        root = _clean_root(root_path)
        if not await source.exists(full_name):
            raise InvalidGitRequestError(f"Repository {full_name!r} is not available from {provider}")
        if await self._store.binding_for_architecture(scope.org_id, scope.architecture_id) is not None:
            raise ConflictError(
                "This architecture is already bound to a repository", code=policy.ERROR_CONFLICT
            )
        existing = await self._store.find_repository(scope.project_id, provider, full_name, root)
        now = utcnow()
        if existing is not None:
            if existing.disconnected_at is None and existing.architecture_id not in (
                None,
                scope.architecture_id,
            ):
                raise ConflictError(
                    "This repository path is already bound to another architecture",
                    code=policy.ERROR_CONFLICT,
                )
            existing.architecture_id = scope.architecture_id
            existing.default_branch = branch
            existing.disconnected_at = None
            existing.updated_at = now
            await self._store.update_repository(existing)
            repository = existing
        else:
            repository = Repository(
                org_id=scope.org_id,
                project_id=scope.project_id,
                architecture_id=scope.architecture_id,
                provider=GitProvider(provider),
                full_name=full_name,
                root_path=root,
                default_branch=branch,
            )
            await self._store.insert_repository(repository)
        await self._record(actor, scope, AuditAction.GIT_REPOSITORY_CONNECTED, repository)
        return repository

    async def binding(self, actor: ActorContext, scope: ArchitectureRef) -> Repository:
        policy.require_read(actor)
        repository = await self._store.binding_for_architecture(scope.org_id, scope.architecture_id)
        if repository is None:
            raise policy.not_found("Repository binding")
        return repository

    async def disconnect(self, actor: ActorContext, scope: ArchitectureRef) -> None:
        policy.require_admin(actor)
        repository = await self._store.binding_for_architecture(scope.org_id, scope.architecture_id)
        if repository is None:
            raise policy.not_found("Repository binding")
        repository.disconnected_at = repository.updated_at = utcnow()
        await self._store.update_repository(repository)
        await self._record(actor, scope, AuditAction.GIT_REPOSITORY_DISCONNECTED, repository)

    # -- syncs ------------------------------------------------------------------------------------

    async def start_sync(
        self, actor: ActorContext, scope: ArchitectureRef, *, branch: str | None, idempotency_key: str
    ) -> tuple[CiSync, bool]:
        policy.require_sync(actor)
        if not idempotency_key or len(idempotency_key) > MAX_IDEMPOTENCY_KEY:
            raise InvalidGitRequestError("An Idempotency-Key header (1..255 chars) is required")
        repository = await self._store.binding_for_architecture(scope.org_id, scope.architecture_id)
        if repository is None:
            raise policy.not_found("Repository binding")
        key_scope = f"POST /v1/architectures/{scope.architecture_id}/git/syncs"
        request_hash = hashlib.sha256(f"{repository.id}:{branch or ''}".encode()).hexdigest()
        stored = await keys.get_response(
            self._session, org_id=scope.org_id, scope=key_scope, key=idempotency_key
        )
        if stored is not None:
            if stored.request_hash != request_hash:
                raise ConflictError(
                    "This Idempotency-Key was used for a different sync", code=policy.ERROR_IDEMPOTENCY
                )
            sync_id = decode(str((stored.response or {}).get("syncId")), IdPrefix.JOB)
            replayed = await self._store.get_sync(sync_id)
            if replayed is not None:
                return replayed, True
        ci_sync = CiSync(
            org_id=scope.org_id,
            repository_id=repository.id,
            commit_sha="",
            branch=branch or repository.default_branch,
            report={"status": "queued", "requestedBy": actor.actor.model_dump(mode="json", by_alias=True)},
        )
        await self._store.insert_sync(ci_sync)
        await keys.store_response(
            self._session,
            org_id=scope.org_id,
            scope=key_scope,
            key=idempotency_key,
            request_hash=request_hash,
            response={"syncId": public_sync_id(ci_sync.id)},
        )
        await self._sync.start(
            SyncStart(
                org_id=scope.org_id,
                project_id=scope.project_id,
                component=SyncComponent.GITHUB,
                trigger=f"{repository.provider.value}.pull",
                architecture_id=scope.architecture_id,
                idempotency_key=sync_attempt_key(ci_sync.id),
            )
        )
        await self._audit.record(
            AuditEntry(
                org_id=scope.org_id,
                actor=actor.actor,
                action=AuditAction.GIT_SYNC_STARTED,
                subject_type="git_sync",
                subject_id=public_sync_id(ci_sync.id),
                project_id=scope.project_id,
                architecture_id=scope.architecture_id,
                detail={"repository": repository.full_name, "branch": ci_sync.branch},
            )
        )
        return ci_sync, False

    def enqueue(self, ci_sync: CiSync) -> None:
        start_in_process(self._runner, ci_sync.id)

    async def get_sync(self, actor: ActorContext, sync_id: UUID) -> tuple[CiSync, Repository]:
        policy.require_read(actor)
        ci_sync = await self._store.get_sync(sync_id)
        if ci_sync is None or ci_sync.org_id != actor.org_id:
            raise policy.not_found("Sync")
        repository = await self._store.get_repository(actor.org_id, ci_sync.repository_id)
        if repository is None or (
            actor.project_ids is not None and repository.project_id not in actor.project_ids
        ):
            raise policy.not_found("Sync")
        return ci_sync, repository

    async def list_syncs(
        self, actor: ActorContext, scope: ArchitectureRef, *, cursor: str | None, limit: int | None
    ) -> SyncPage:
        policy.require_read(actor)
        repository = await self._store.binding_for_architecture(scope.org_id, scope.architecture_id)
        if repository is None:
            return SyncPage(data=(), next_cursor=None)
        size = clamp_limit(limit)
        rows = await self._store.list_syncs(scope.org_id, repository.id, after=_after(cursor), limit=size + 1)
        page, more = rows[:size], len(rows) > size
        next_cursor = (
            encode_cursor(page[-1].created_at, public_sync_id(page[-1].id)) if more and page else None
        )
        return SyncPage(data=tuple(page), next_cursor=next_cursor)

    async def comment(
        self, actor: ActorContext, sync_id: UUID, *, architecture_slug: str | None = None
    ) -> str:
        ci_sync, repository = await self.get_sync(actor, sync_id)
        report = ci_sync.report or {}
        if report.get("status") not in {"succeeded", "failed"}:
            raise ConflictError("The sync has not finished yet", code="OCTO_GIT_409_NOT_FINISHED")
        links = {"Sync": f"/v1/orgs/{_org_ref(actor)}/git/syncs/{public_sync_id(ci_sync.id)}"}
        proposal = (report.get("import") or {}).get("proposalId")
        if proposal:
            links["Proposal"] = f"/v1/proposals/{proposal}"
        run = (report.get("findings") or {}).get("runId")
        if run:
            links["Scan"] = f"/v1/runs/{run}"
        return render_comment(report, architecture=architecture_slug or repository.full_name, links=links)

    # -- helpers ----------------------------------------------------------------------------------

    async def _record(
        self, actor: ActorContext, scope: ArchitectureRef, action: AuditAction, repository: Repository
    ) -> None:
        await self._audit.record(
            AuditEntry(
                org_id=scope.org_id,
                actor=actor.actor,
                action=action,
                subject_type="repository",
                subject_id=str(repository.id),
                project_id=scope.project_id,
                architecture_id=scope.architecture_id,
                detail={
                    "provider": repository.provider.value,
                    "fullName": repository.full_name,
                    "rootPath": repository.root_path,
                    "branch": repository.default_branch,
                },
            )
        )


def _org_ref(actor: ActorContext) -> str:
    return actor.org_slug or encode(IdPrefix.ORGANIZATION, actor.org_id)


def _clean_root(root_path: str) -> str:
    root = (root_path or ".").strip().strip("/") or "."
    if root.startswith("..") or "/../" in f"/{root}/" or "\\" in root:
        raise InvalidGitRequestError("rootPath must stay inside the repository")
    return root


def _after(cursor: str | None) -> CursorKey | None:
    if not cursor:
        return None
    try:
        moment, public = decode_cursor(cursor)
        return moment, decode(public, IdPrefix.JOB)
    except ValueError as exc:
        raise InvalidGitRequestError("Malformed cursor") from exc


__all__ = ["ArchitectureRef", "GitService", "InvalidGitRequestError", "SyncPage"]

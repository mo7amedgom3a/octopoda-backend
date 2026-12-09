"""Receive a signed GitHub webhook, deduplicate it and turn it into work.

The route hands the raw body and headers here. After the signature check the payload is untrusted
data: the parsers in ``domain/webhooks.py`` extract the repository, branch, commit and paths, and
only *bound* repositories of *active* installations produce a sync. An unknown repository, an
unmatched branch/folder or an unsupported event is recorded as ``ignored`` and returns 202 — never a
hint about another tenant.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.modules.git_integration.application.rate_limit import RateLimiter
from app.modules.git_integration.application.services import GitService
from app.modules.git_integration.domain.entities import Installation, PullRequest, Repository, WebhookDelivery
from app.modules.git_integration.domain.repositories import GitStore
from app.modules.git_integration.domain.value_objects import (
    DeliveryStatus,
    GitProvider,
    InstallationStatus,
    PullRequestState,
)
from app.modules.git_integration.domain.webhooks import (
    SUPPORTED_EVENTS,
    PullRequestEvent,
    WebhookPayloadError,
    installation_external_id,
    parse_installation_repositories,
    parse_pull_request,
    parse_push,
    verify_signature,
)
from app.shared.audit import AuditAction, AuditEntry, AuditOutcome, AuditTrail
from app.shared.clock import utcnow
from app.shared.vocabulary import ActorRef, ActorType

log = get_logger(__name__)

PROVIDER = GitProvider.GITHUB
GITHUB_WEBHOOK_ACTOR = ActorRef(type=ActorType.CI, id="github-webhook", name="GitHub webhook")
ACCEPTED = "accepted"
DUPLICATE = "duplicate"
IGNORED = "ignored"
REJECTED = "rejected"
FAILED = "failed"


class _DeliveryRejectedError(Exception):
    """Short-circuit the receive pipeline with a final outcome."""

    def __init__(self, outcome: DeliveryOutcome) -> None:
        super().__init__(outcome.status)
        self.outcome = outcome


@dataclass(frozen=True, slots=True)
class DeliveryOutcome:
    status: str
    http_status: int
    delivery_id: UUID | None = None
    syncs: tuple[Any, ...] = ()  # CiSync rows the route enqueues after committing
    detail: dict[str, Any] = field(default_factory=dict)
    retry_after: int | None = None


class WebhookService:
    def __init__(
        self,
        session: AsyncSession,
        store: GitStore,
        git: GitService,
        audit: AuditTrail,
        limiter: RateLimiter,
        *,
        secret: str | None,
        per_minute: int = 600,
        max_bytes: int = 2_000_000,
    ) -> None:
        self._session = session
        self._store = store
        self._git = git
        self._audit = audit
        self._limiter = limiter
        self._secret = secret or ""
        self._per_minute = per_minute
        self._max_bytes = max_bytes

    @property
    def configured(self) -> bool:
        return bool(self._secret)

    async def receive(
        self, *, event: str, delivery: str, signature: str | None, body: bytes
    ) -> DeliveryOutcome:
        try:
            payload = await self._verify(event=event, delivery=delivery, signature=signature, body=body)
            record, replay = await self._record(event=event, delivery=delivery)
        except _DeliveryRejectedError as rejected:
            return rejected.outcome
        if replay is not None:
            return replay
        status, syncs, detail, org_id = await self._run(event, payload)
        record.status = status
        record.processed_at = utcnow()
        record.org_id = org_id
        record.error = detail or None
        await self._store.update_delivery(record)
        await self._audit_entry(record, status, detail, org_id)
        return DeliveryOutcome(
            status=_outcome_of(status),
            http_status=202 if status is not DeliveryStatus.REJECTED else 400,
            delivery_id=record.id,
            syncs=tuple(syncs),
            detail=detail,
        )

    def enqueue(self, syncs: tuple[Any, ...]) -> None:
        """Start the jobs after the caller committed their rows."""
        for sync in syncs:
            self._git.enqueue(sync)

    # -- verification and dedupe ------------------------------------------------------------------

    async def _verify(
        self, *, event: str, delivery: str, signature: str | None, body: bytes
    ) -> dict[str, Any]:
        if not self.configured:
            # Behave as if the endpoint did not exist: no configuration, nothing to verify with.
            raise _DeliveryRejectedError(DeliveryOutcome(IGNORED, 404))
        if len(body) > self._max_bytes:
            raise _DeliveryRejectedError(
                DeliveryOutcome(REJECTED, 413, detail={"reason": "payload too large"})
            )
        if not verify_signature(self._secret, body, signature):
            log.warning("git.webhook.bad_signature", github_event=event, delivery=delivery)
            raise _DeliveryRejectedError(DeliveryOutcome(REJECTED, 401, detail={"reason": "bad signature"}))
        try:
            payload = json.loads(body)
        except ValueError as exc:
            raise _DeliveryRejectedError(
                DeliveryOutcome(REJECTED, 400, detail={"reason": "body is not JSON"})
            ) from exc
        if not isinstance(payload, dict):
            raise _DeliveryRejectedError(
                DeliveryOutcome(REJECTED, 400, detail={"reason": "body is not an object"})
            )
        installation = installation_external_id(payload)
        retry_after = await self._limiter.retry_after(installation or "unknown", self._per_minute)
        if retry_after is not None:
            raise _DeliveryRejectedError(
                DeliveryOutcome(REJECTED, 429, retry_after=retry_after, detail={"reason": "rate limited"})
            )
        return payload

    async def _record(self, *, event: str, delivery: str) -> tuple[WebhookDelivery, DeliveryOutcome | None]:
        delivery_id = delivery[:128]
        record = WebhookDelivery(
            provider=PROVIDER, delivery_id=delivery_id, event=event[:64], signature_valid=True
        )
        if await self._store.insert_delivery(record):
            return record, None
        existing = await self._store.get_delivery(PROVIDER.value, delivery_id)
        if existing is None or existing.status is not DeliveryStatus.FAILED:
            return record, DeliveryOutcome(DUPLICATE, 202, delivery_id=existing.id if existing else None)
        existing.status = DeliveryStatus.RECEIVED  # a failed attempt may be retried by GitHub
        existing.signature_valid = True
        return existing, None

    async def _run(
        self, event: str, payload: dict[str, Any]
    ) -> tuple[DeliveryStatus, list[Any], dict[str, Any], UUID | None]:
        try:
            return await self._dispatch(event, payload)
        except WebhookPayloadError as exc:
            return DeliveryStatus.REJECTED, [], {"reason": str(exc)}, None
        except Exception as exc:  # noqa: BLE001 - a delivery must end in a visible state
            log.warning("git.webhook.failed", github_event=event, error=type(exc).__name__)
            return (
                DeliveryStatus.FAILED,
                [],
                {"reason": f"{type(exc).__name__}: {exc}"[:300]},
                None,
            )

    async def _audit_entry(
        self,
        record: WebhookDelivery,
        status: DeliveryStatus,
        detail: dict[str, Any],
        org_id: UUID | None,
    ) -> None:
        if org_id is None:
            return
        await self._audit.record(
            AuditEntry(
                org_id=org_id,
                actor=GITHUB_WEBHOOK_ACTOR,
                action=AuditAction.GIT_WEBHOOK,
                subject_type="webhook_delivery",
                subject_id=str(record.id),
                outcome=(
                    AuditOutcome.SUCCESS
                    if status in {DeliveryStatus.PROCESSED, DeliveryStatus.IGNORED}
                    else AuditOutcome.FAILURE
                ),
                detail={
                    "event": record.event,
                    "delivery": record.delivery_id,
                    "status": status.value,
                    **{key: value for key, value in detail.items() if key != "reason"},
                },
            )
        )

    # -- dispatch ---------------------------------------------------------------------------------

    async def _dispatch(
        self, event: str, payload: dict[str, Any]
    ) -> tuple[DeliveryStatus, list[Any], dict[str, Any], UUID | None]:
        if event not in SUPPORTED_EVENTS:
            return DeliveryStatus.IGNORED, [], {"reason": f"event {event!r} is not handled"}, None
        if event == "installation":
            return await self._installation(payload)
        if event == "installation_repositories":
            return await self._installation_repositories(payload)
        if event == "push":
            return await self._push(payload)
        return await self._pull_request(payload)

    async def _installation(
        self, payload: dict[str, Any]
    ) -> tuple[DeliveryStatus, list[Any], dict[str, Any], UUID | None]:
        external_id = installation_external_id(payload)
        action = str(payload.get("action") or "")
        status = {
            "created": InstallationStatus.ACTIVE,
            "unsuspend": InstallationStatus.ACTIVE,
            "suspend": InstallationStatus.SUSPENDED,
            "deleted": InstallationStatus.UNINSTALLED,
        }.get(action)
        if external_id is None or status is None:
            return DeliveryStatus.IGNORED, [], {"reason": f"installation action {action!r}"}, None
        installation = await self._store.find_installation_by_external(PROVIDER.value, external_id)
        if installation is None:
            # Installed without going through our setup URL: legitimate, but not bound to a tenant.
            return DeliveryStatus.IGNORED, [], {"reason": "unknown installation"}, None
        installation = await self._store.upsert_installation(_with_status(installation, status, payload))
        return (
            DeliveryStatus.PROCESSED,
            [],
            {"installation": installation.account_login, "action": action},
            installation.org_id,
        )

    async def _installation_repositories(
        self, payload: dict[str, Any]
    ) -> tuple[DeliveryStatus, list[Any], dict[str, Any], UUID | None]:
        event = parse_installation_repositories(payload)
        installation = await self._store.find_installation_by_external(PROVIDER.value, event.external_id)
        if installation is None:
            return DeliveryStatus.IGNORED, [], {"reason": "unknown installation"}, None
        disconnected = 0
        if event.action == "removed":
            disconnected = await self._store.disconnect_repositories(
                PROVIDER.value, event.external_id, list(event.full_names)
            )
        return (
            DeliveryStatus.PROCESSED,
            [],
            {"removed": len(event.full_names), "disconnected": disconnected},
            installation.org_id,
        )

    async def _push(
        self, payload: dict[str, Any]
    ) -> tuple[DeliveryStatus, list[Any], dict[str, Any], UUID | None]:
        event = parse_push(payload)
        bindings = await self._store.bindings_for_full_name(PROVIDER.value, event.full_name)
        if not bindings:
            return DeliveryStatus.IGNORED, [], {"reason": "repository is not bound"}, None
        matched = [
            binding
            for binding in bindings
            if binding.matches_branch(event.branch) and binding.watches_paths(list(event.paths))
        ]
        if not matched:
            return (
                DeliveryStatus.IGNORED,
                [],
                {"reason": "branch or folder is not watched", "branch": event.branch},
                bindings[0].org_id,
            )
        created: list[Any] = []
        for binding in matched:
            sync, replayed = await self._git.sync_from_event(
                binding, branch=event.branch, commit_sha=event.commit_sha
            )
            if not replayed:
                created.append(sync)
        return (
            DeliveryStatus.PROCESSED,
            created,
            {"branch": event.branch, "commit": event.commit_sha, "syncs": len(created)},
            matched[0].org_id,
        )

    async def _pull_request(
        self, payload: dict[str, Any]
    ) -> tuple[DeliveryStatus, list[Any], dict[str, Any], UUID | None]:
        event = parse_pull_request(payload)
        bindings = await self._store.bindings_for_full_name(PROVIDER.value, event.full_name)
        if not bindings:
            return DeliveryStatus.IGNORED, [], {"reason": "repository is not bound"}, None
        for binding in bindings:
            await self._track(binding.org_id, binding.id, event)
            if event.action == "closed" and is_sync_branch(binding, event.head_branch):
                await self._settle_export(binding, merged=event.merged)
        if event.action == "closed":
            if not event.merged:
                return (
                    DeliveryStatus.PROCESSED,
                    [],
                    {"pullRequest": event.number, "merged": False},
                    bindings[0].org_id,
                )
            return await self._merged(bindings, event)
        if event.action not in {"opened", "synchronize", "reopened", "ready_for_review"}:
            return DeliveryStatus.IGNORED, [], {"reason": f"pull_request {event.action!r}"}, None
        matched = [
            binding
            for binding in bindings
            if (binding.matches_branch(event.base_branch) or binding.matches_branch(event.head_branch))
            # Our own sync PR holds the platform's render (planned before the push): no sync.
            and not is_sync_branch(binding, event.head_branch)
        ]
        if not matched:
            return (
                DeliveryStatus.IGNORED,
                [],
                {"reason": "neither branch is watched (or it is the sync PR)", "branch": event.head_branch},
                bindings[0].org_id,
            )
        created: list[Any] = []
        for binding in matched:
            sync, replayed = await self._git.sync_from_event(
                binding,
                branch=event.head_branch or event.base_branch,
                commit_sha=event.head_sha,
                pr_number=event.number,
                base_commit=event.base_sha,
            )
            if not replayed:
                created.append(sync)
        return (
            DeliveryStatus.PROCESSED,
            created,
            {"pullRequest": event.number, "commit": event.head_sha, "syncs": len(created)},
            matched[0].org_id,
        )

    async def _merged(
        self, bindings: list[Any], event: PullRequestEvent
    ) -> tuple[DeliveryStatus, list[Any], dict[str, Any], UUID | None]:
        commit = event.merge_commit_sha or event.base_sha
        matched = [binding for binding in bindings if binding.matches_branch(event.base_branch)]
        created: list[Any] = []
        for binding in matched:
            if not commit:
                continue
            sync, replayed = await self._git.sync_from_event(
                binding, branch=event.base_branch, commit_sha=commit, pr_number=event.number
            )
            if not replayed:
                created.append(sync)
        return (
            DeliveryStatus.PROCESSED,
            created,
            {"pullRequest": event.number, "merged": True, "commit": commit or None, "syncs": len(created)},
            bindings[0].org_id,
        )

    async def _settle_export(self, binding: Repository, *, merged: bool) -> None:
        """Our sync PR closed: merged, its baseline is now what the default branch holds."""
        if binding.pending_baseline is None:
            return
        if merged:
            binding.export_baseline = binding.pending_baseline
        binding.pending_baseline = None
        binding.updated_at = utcnow()
        await self._store.update_repository(binding)

    async def _track(self, org_id: UUID, repository_id: UUID, event: PullRequestEvent) -> None:
        """Keep the local row of a PR Octopoda opened in step with GitHub's state."""
        existing = await self._store.find_pull_request(org_id, repository_id, event.number)
        if existing is None:
            if event.action == "closed" and event.merged and event.merge_commit_sha:
                await self._store.insert_pull_request(
                    PullRequest(
                        org_id=org_id,
                        repository_id=repository_id,
                        number=event.number,
                        url=event.url,
                        branch=event.head_branch or event.base_branch,
                        base_branch=event.base_branch,
                        state=PullRequestState.MERGED,
                        head_sha=event.head_sha,
                        merge_commit_sha=event.merge_commit_sha,
                        merged_at=utcnow(),
                        opened_at=utcnow(),
                    )
                )
            return
        if event.action == "closed":
            existing.state = PullRequestState.MERGED if event.merged else PullRequestState.CLOSED
            existing.merge_commit_sha = event.merge_commit_sha or existing.merge_commit_sha
            existing.merged_at = utcnow() if event.merged else existing.merged_at
        elif event.action == "reopened":
            existing.state = PullRequestState.OPEN
        existing.head_sha = event.head_sha or existing.head_sha
        existing.url = event.url or existing.url
        existing.updated_at = utcnow()
        await self._store.update_pull_request(existing)


def is_sync_branch(binding: Repository, branch: str | None) -> bool:
    """``branch`` is the binding's rolling sync branch (or one cut from it, ``…-v<seq>``)."""
    if not branch:
        return False
    stem = binding.rolling_branch.rstrip("/")
    head, _, tail = stem.rpartition("-v")
    root = head if head and tail.isdigit() else stem
    if branch in {stem, root}:
        return True
    cut = branch.removeprefix(root + "-v")
    return cut != branch and cut.isdigit()


def _with_status(
    installation: Installation, status: InstallationStatus, payload: dict[str, Any]
) -> Installation:
    account = payload.get("installation", {}).get("account")
    installation.status = status
    installation.updated_at = utcnow()
    if isinstance(account, dict):
        installation.account_login = str(account.get("login") or installation.account_login)[:200]
        installation.account_type = str(account.get("type") or installation.account_type)[:32]
    return installation


def _outcome_of(status: DeliveryStatus) -> str:
    return {
        DeliveryStatus.PROCESSED: ACCEPTED,
        DeliveryStatus.IGNORED: IGNORED,
        DeliveryStatus.REJECTED: REJECTED,
        DeliveryStatus.DUPLICATE: DUPLICATE,
        DeliveryStatus.FAILED: FAILED,
    }.get(status, FAILED)


__all__ = ["DeliveryOutcome", "WebhookService"]

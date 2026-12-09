"""GitHub webhook rules (pure): signature, event shape, what a delivery should trigger.

The payload is untrusted input. Everything here reads it defensively — bounded, no evaluation, no
interpolation into commands — and returns plain data the application layer acts on.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field
from typing import Any

#: GitHub signs the raw body with HMAC-SHA256 and sends ``sha256=<hex>``.
SIGNATURE_PREFIX = "sha256="
SUPPORTED_EVENTS = frozenset({"push", "pull_request", "installation", "installation_repositories"})
MAX_STRING = 500
MAX_PATHS = 1000


class WebhookPayloadError(ValueError):
    """The body is signed but not a payload this module understands."""


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    """Constant-time HMAC check; ``None``/malformed headers never match."""
    if not secret or not header or not header.startswith(SIGNATURE_PREFIX):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    provided = header[len(SIGNATURE_PREFIX) :].strip().lower()
    return hmac.compare_digest(expected, provided)


def installation_external_id(payload: dict[str, Any]) -> str | None:
    installation = payload.get("installation")
    if not isinstance(installation, dict):
        return None
    value = installation.get("id")
    return str(value) if isinstance(value, int | str) and str(value) else None


@dataclass(frozen=True, slots=True)
class PushEvent:
    full_name: str
    branch: str
    commit_sha: str
    paths: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class PullRequestEvent:
    full_name: str
    number: int
    action: str  # opened | synchronize | reopened | closed | ...
    head_branch: str
    head_sha: str
    base_branch: str
    base_sha: str
    merged: bool
    merge_commit_sha: str | None
    url: str | None = None


@dataclass(frozen=True, slots=True)
class InstallationRepositoriesEvent:
    external_id: str
    action: str  # added | removed
    full_names: tuple[str, ...] = field(default_factory=tuple)


def _text(value: object, *, limit: int = MAX_STRING) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _repository_full_name(payload: dict[str, Any]) -> str:
    repository = payload.get("repository")
    if not isinstance(repository, dict):
        raise WebhookPayloadError("the payload has no repository")
    full_name = _text(repository.get("full_name"))
    if not full_name or full_name.count("/") != 1:
        raise WebhookPayloadError("the payload's repository name is not owner/name")
    return full_name


def parse_push(payload: dict[str, Any]) -> PushEvent:
    full_name = _repository_full_name(payload)
    ref = _text(payload.get("ref"))
    branch = ref.removeprefix("refs/heads/") if ref.startswith("refs/heads/") else ""
    if not branch:
        raise WebhookPayloadError("a push without a branch ref is not a branch sync")
    commit_sha = _text(payload.get("after")) or _text(payload.get("head_commit", {}).get("id"))
    if not commit_sha:
        raise WebhookPayloadError("the push has no head commit")
    return PushEvent(
        full_name=full_name,
        branch=branch,
        commit_sha=commit_sha,
        paths=tuple(_push_paths(payload)),
    )


def _push_paths(payload: dict[str, Any]) -> list[str]:
    """Every path the push touched (bounded); an empty list means "unknown, treat as all"."""
    paths: list[str] = []
    commits = payload.get("commits")
    if not isinstance(commits, list):
        return paths
    for commit in commits:
        if not isinstance(commit, dict):
            continue
        for key in ("added", "modified", "removed"):
            values = commit.get(key)
            if not isinstance(values, list):
                continue
            for value in values:
                path = _text(value)
                if path and path not in paths:
                    paths.append(path)
                if len(paths) >= MAX_PATHS:
                    return paths
    return paths


def parse_pull_request(payload: dict[str, Any]) -> PullRequestEvent:
    full_name = _repository_full_name(payload)
    pull = payload.get("pull_request")
    if not isinstance(pull, dict):
        raise WebhookPayloadError("the payload has no pull request")
    number = pull.get("number") or payload.get("number")
    if not isinstance(number, int) or number <= 0:
        raise WebhookPayloadError("the pull request has no number")
    head_value = pull.get("head")
    base_value = pull.get("base")
    head: dict[str, Any] = head_value if isinstance(head_value, dict) else {}
    base: dict[str, Any] = base_value if isinstance(base_value, dict) else {}
    head_sha = _text(head.get("sha"))
    if not head_sha:
        raise WebhookPayloadError("the pull request has no head commit")
    return PullRequestEvent(
        full_name=full_name,
        number=number,
        action=_text(payload.get("action")) or "unknown",
        head_branch=_text(head.get("ref")),
        head_sha=head_sha,
        base_branch=_text(base.get("ref")),
        base_sha=_text(base.get("sha")),
        merged=bool(pull.get("merged")),
        merge_commit_sha=_text(pull.get("merge_commit_sha")) or None,
        url=_text(pull.get("html_url")) or None,
    )


def parse_installation_repositories(payload: dict[str, Any]) -> InstallationRepositoriesEvent:
    external_id = installation_external_id(payload)
    if not external_id:
        raise WebhookPayloadError("the payload has no installation")
    action = _text(payload.get("action"))
    if action not in {"added", "removed"}:
        raise WebhookPayloadError(f"unsupported installation_repositories action {action!r}")
    names: list[str] = []
    for key in ("repositories_added", "repositories_removed"):
        values = payload.get(key)
        if not isinstance(values, list):
            continue
        for item in values:
            full_name = _text(item.get("full_name")) if isinstance(item, dict) else ""
            if full_name:
                names.append(full_name)
    return InstallationRepositoriesEvent(
        external_id=external_id, action=action, full_names=tuple(sorted(set(names)))
    )


__all__ = [
    "MAX_PATHS",
    "SIGNATURE_PREFIX",
    "SUPPORTED_EVENTS",
    "InstallationRepositoriesEvent",
    "PullRequestEvent",
    "PushEvent",
    "WebhookPayloadError",
    "installation_external_id",
    "parse_installation_repositories",
    "parse_pull_request",
    "parse_push",
    "verify_signature",
]

"""Git integration value objects."""

from enum import StrEnum


class GitProvider(StrEnum):
    GITHUB = "github"
    GITLAB = "gitlab"  # P2
    MOCK = "mock"  # fixture repositories (examples/repos) until the GitHub App lands


class DeliveryStatus(StrEnum):
    RECEIVED = "received"
    PROCESSED = "processed"
    DUPLICATE = "duplicate"
    REJECTED = "rejected"  # bad signature / stale timestamp
    FAILED = "failed"


class Verdict(StrEnum):
    PASS = "pass"  # noqa: S105 - verdict value, not a secret
    WARN = "warn"
    FAIL = "fail"


class PullRequestState(StrEnum):
    DRAFT = "draft"
    OPEN = "open"
    MERGED = "merged"
    CLOSED = "closed"

"""Git integration value objects."""

from enum import StrEnum


class GitProvider(StrEnum):
    GITHUB = "github"
    GITLAB = "gitlab"  # P2
    MOCK = "mock"  # fixture repositories (examples/repos) for local development and tests


class InstallationStatus(StrEnum):
    """A GitHub App installation the org authorised (the repository scope it picked)."""

    ACTIVE = "active"
    SUSPENDED = "suspended"
    UNINSTALLED = "uninstalled"
    #: An installation we could not resolve any more; kept for the audit trail, never used to sync.
    UNKNOWN = "unknown"


class DeliveryStatus(StrEnum):
    RECEIVED = "received"
    PROCESSED = "processed"
    DUPLICATE = "duplicate"
    IGNORED = "ignored"  # an event or repository this org does not sync (no state change)
    REJECTED = "rejected"  # bad signature / oversized payload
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

"""Webhook rules: signature, payload parsing and what a delivery is allowed to trigger."""

from __future__ import annotations

import hashlib
import hmac

import pytest

from app.modules.git_integration.domain.webhooks import (
    WebhookPayloadError,
    installation_external_id,
    parse_installation_repositories,
    parse_pull_request,
    parse_push,
    verify_signature,
)

SECRET = "a-webhook-secret-long-enough"  # noqa: S105 - a test signing secret


def sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


# --- signature -----------------------------------------------------------------------------------


def test_a_valid_signature_matches() -> None:
    body = b'{"zen": "Keep it logically awesome."}'
    assert verify_signature(SECRET, body, sign(body)) is True


def test_a_tampered_body_does_not_match() -> None:
    body = b'{"zen": "original"}'
    assert verify_signature(SECRET, b'{"zen": "changed"}', sign(body)) is False


@pytest.mark.parametrize("header", [None, "", "sha1=abc", "sha256=", "sha256=deadbeef"])
def test_malformed_or_missing_signatures_never_match(header: str | None) -> None:
    assert verify_signature(SECRET, b"{}", header) is False


def test_another_secret_does_not_match() -> None:
    body = b"{}"
    assert verify_signature("another-secret", body, sign(body)) is False


# --- push ----------------------------------------------------------------------------------------


def test_a_branch_push_reports_the_branch_commit_and_paths() -> None:
    event = parse_push(
        {
            "ref": "refs/heads/main",
            "after": "a" * 40,
            "repository": {"full_name": "acme/orders-infra"},
            "commits": [
                {"added": ["infra/main.tf"], "modified": ["README.md"], "removed": []},
                {"modified": ["infra/main.tf"]},
            ],
        }
    )
    assert event.branch == "main"
    assert event.commit_sha == "a" * 40
    assert event.paths == ("infra/main.tf", "README.md")


def test_a_tag_push_is_not_a_branch_sync() -> None:
    with pytest.raises(WebhookPayloadError):
        parse_push(
            {
                "ref": "refs/tags/v1",
                "after": "a" * 40,
                "repository": {"full_name": "acme/orders-infra"},
            }
        )


def test_a_push_without_commits_reports_no_paths() -> None:
    event = parse_push({"ref": "refs/heads/main", "after": "b" * 40, "repository": {"full_name": "acme/x"}})
    assert event.paths == ()


def test_a_push_without_a_repository_is_refused() -> None:
    with pytest.raises(WebhookPayloadError):
        parse_push({"ref": "refs/heads/main", "after": "a" * 40})


# --- pull requests -------------------------------------------------------------------------------


def pull_request_payload(**overrides: object) -> dict[str, object]:
    base = {
        "action": "synchronize",
        "number": 41,
        "repository": {"full_name": "acme/orders-infra"},
        "pull_request": {
            "number": 41,
            "merged": False,
            "merge_commit_sha": None,
            "html_url": "https://github.com/acme/orders-infra/pull/41",
            "head": {"ref": "feature/queue", "sha": "c" * 40},
            "base": {"ref": "main", "sha": "d" * 40},
        },
    }
    base.update(overrides)
    return base


def test_a_pull_request_reports_both_branches_and_the_head_commit() -> None:
    event = parse_pull_request(pull_request_payload())
    assert (event.number, event.action) == (41, "synchronize")
    assert (event.head_branch, event.head_sha) == ("feature/queue", "c" * 40)
    assert (event.base_branch, event.base_sha) == ("main", "d" * 40)
    assert event.merged is False
    assert event.url and event.url.endswith("/pull/41")


def test_a_merged_pull_request_reports_the_merge_commit() -> None:
    payload = pull_request_payload(action="closed")
    payload["pull_request"]["merged"] = True  # type: ignore[index]
    payload["pull_request"]["merge_commit_sha"] = "e" * 40  # type: ignore[index]
    event = parse_pull_request(payload)
    assert event.merged is True
    assert event.merge_commit_sha == "e" * 40


def test_a_pull_request_without_a_head_commit_is_refused() -> None:
    payload = pull_request_payload()
    payload["pull_request"]["head"] = {}  # type: ignore[index]
    with pytest.raises(WebhookPayloadError):
        parse_pull_request(payload)


# --- installation scope --------------------------------------------------------------------------


def test_the_installation_id_is_read_from_any_event() -> None:
    assert installation_external_id({"installation": {"id": 42}}) == "42"
    assert installation_external_id({"installation": {"id": "42"}}) == "42"
    assert installation_external_id({}) is None


def test_removed_repositories_are_collected() -> None:
    event = parse_installation_repositories(
        {
            "action": "removed",
            "installation": {"id": 7},
            "repositories_removed": [
                {"full_name": "acme/orders-infra"},
                {"full_name": "acme/payments-infra"},
            ],
        }
    )
    assert event.external_id == "7"
    assert event.action == "removed"
    assert event.full_names == ("acme/orders-infra", "acme/payments-infra")


def test_an_unknown_installation_scope_action_is_refused() -> None:
    with pytest.raises(WebhookPayloadError):
        parse_installation_repositories(
            {"action": "renamed", "installation": {"id": 7}, "repositories_added": []}
        )

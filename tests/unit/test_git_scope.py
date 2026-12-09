"""Binding scope rules and the signed install state (pure, no database)."""

from __future__ import annotations

import time

import jwt
import pytest

from app.core.config import Settings
from app.modules.git_integration.application.install_state import (
    STATE_AUDIENCE,
    InstallStateError,
    InstallStateSigner,
)
from app.modules.git_integration.application.policy import (
    InvalidGitRequestError,
    clean_branches,
    clean_root,
    clean_roots,
)
from app.modules.git_integration.domain.entities import Repository
from app.modules.git_integration.domain.value_objects import GitProvider
from app.shared.ids import new_id

# --- roots and branches -------------------------------------------------------------------------


@pytest.mark.parametrize(("value", "expected"), [("", "."), (".", "."), ("infra/prod", "infra/prod")])
def test_roots_are_normalized(value: str, expected: str) -> None:
    assert clean_root(value) == expected


@pytest.mark.parametrize("value", ["/etc", "../x", "infra/../prod", "a\\b", ".."])
def test_roots_cannot_escape_the_repository(value: str) -> None:
    with pytest.raises(InvalidGitRequestError):
        clean_root(value)


def test_roots_deduplicate_and_keep_the_plan_root_first() -> None:
    assert clean_roots(["infra/prod", "infra/prod/", "modules"], primary="infra/prod") == (
        "infra/prod",
        "modules",
    )
    assert clean_roots([], primary="infra") == ("infra",)


def test_too_many_roots_are_refused() -> None:
    with pytest.raises(InvalidGitRequestError):
        clean_roots([f"r{index}" for index in range(21)], primary=".")


def test_branches_keep_globs_and_default_to_the_default_branch() -> None:
    assert clean_branches([], default="main") == ("main",)
    assert clean_branches([" main ", "release/*", "release/*"], default="main") == (
        "main",
        "release/*",
    )


@pytest.mark.parametrize("value", ["", "  ", "..", "main..x", "main;rm -rf", "main/"])
def test_invalid_branch_patterns_are_refused(value: str) -> None:
    with pytest.raises(InvalidGitRequestError):
        clean_branches([value], default="main")


def test_branch_whitespace_is_trimmed() -> None:
    assert clean_branches(["  main\n"], default="develop") == ("main",)


def test_too_many_branches_are_refused() -> None:
    with pytest.raises(InvalidGitRequestError):
        clean_branches([f"b{index}" for index in range(21)], default="main")


# --- what a webhook event matches ----------------------------------------------------------------


def repository(**overrides: object) -> Repository:
    base = {
        "org_id": new_id(),
        "project_id": new_id(),
        "provider": GitProvider.GITHUB,
        "full_name": "acme/orders-infra",
        "default_branch": "main",
    }
    return Repository(**{**base, **overrides})  # type: ignore[arg-type]


def test_a_binding_matches_its_default_branch_only_by_default() -> None:
    bound = repository()
    assert bound.matches_branch("main")
    assert not bound.matches_branch("feature/x")


def test_branch_patterns_are_globs() -> None:
    bound = repository(branches=("release/*", "hotfix-?"))
    assert bound.matches_branch("release/2026-12")
    assert bound.matches_branch("hotfix-1")
    assert not bound.matches_branch("feature/x")


def test_watched_folders_narrow_the_folders_that_trigger_a_sync() -> None:
    bound = repository(root_path="infra/prod", root_paths=("infra/prod", "modules"))
    assert bound.watches_paths(["infra/prod/main.tf"])
    assert bound.watches_paths(["modules/net/vpc.tf"])
    assert not bound.watches_paths(["app/server.py"])
    assert bound.watches_paths([])  # an unknown path list is treated as "everything changed"


def test_the_repository_root_watches_everything() -> None:
    bound = repository()
    assert bound.watch_roots == (".",)
    assert bound.watches_paths(["app/server.py"])
    assert bound.watch_branches == ("main",)


def test_scope_columns_read_back_empty_before_they_existed() -> None:
    bound = Repository.model_validate(
        {
            "org_id": new_id(),
            "project_id": new_id(),
            "full_name": "acme/orders-infra",
            "root_path": "infra",
            "root_paths": None,
            "branches": None,
        }
    )
    assert bound.root_paths == () and bound.watch_roots == ("infra",)


# --- install state ------------------------------------------------------------------------------


def test_install_state_round_trips() -> None:
    signer = InstallStateSigner("test-secret-that-is-long-enough-32")
    org, project, architecture = new_id(), new_id(), new_id()
    token, expires_at = signer.issue(
        org_id=org, project_id=project, architecture_id=architecture, actor_id="usr_1"
    )
    state = signer.verify(token)
    assert (state.org_id, state.project_id, state.architecture_id) == (org, project, architecture)
    assert state.actor_id == "usr_1"
    assert state.jti and expires_at > state.expires_at.replace(microsecond=0)


def test_a_tampered_state_is_refused() -> None:
    signer = InstallStateSigner("test-secret-that-is-long-enough-32")
    token, _ = signer.issue(org_id=new_id(), project_id=new_id(), architecture_id=new_id(), actor_id="u")
    with pytest.raises(InstallStateError):
        signer.verify(token[:-4] + "aaaa")


def test_an_expired_state_is_refused() -> None:
    secret = "test-secret-that-is-long-enough-32"  # noqa: S105 - a test signing key
    expired = jwt.encode(
        {
            "iss": "octopoda",
            "aud": STATE_AUDIENCE,
            "typ": "git_install",
            "jti": "j",
            "iat": int(time.time()) - 7200,
            "exp": int(time.time()) - 3600,
            "org": str(new_id()),
            "prj": str(new_id()),
            "arc": str(new_id()),
            "sub": "u",
        },
        secret,
        algorithm="HS256",
    )
    with pytest.raises(InstallStateError):
        InstallStateSigner(secret).verify(expired)


def test_a_state_for_another_purpose_is_refused() -> None:
    secret = "test-secret-that-is-long-enough-32"  # noqa: S105 - a test signing key
    token = jwt.encode(
        {
            "iss": "octopoda",
            "aud": STATE_AUDIENCE,
            "typ": "something_else",
            "jti": "j",
            "iat": int(time.time()),
            "exp": int(time.time()) + 600,
            "org": str(new_id()),
            "prj": str(new_id()),
            "arc": str(new_id()),
            "sub": "u",
        },
        secret,
        algorithm="HS256",
    )
    with pytest.raises(InstallStateError):
        InstallStateSigner(secret).verify(token)


# --- the App private key: inline PEM or a file ------------------------------------------------


def test_the_private_key_can_come_from_a_file(tmp_path) -> None:
    key = tmp_path / "github-app.pem"
    key.write_text("-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----\n")
    settings = Settings(
        _env_file=None,  # a machine .env may configure a real App
        github_enabled=False,
        github_app_private_key_path=str(key),
        auth_jwt_secret="test-secret-that-is-long-enough-32",  # noqa: S106 - test value
    )
    assert settings.github_private_key() == (
        "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----"
    )


def test_an_inline_key_wins_over_the_path(tmp_path) -> None:
    key = tmp_path / "github-app.pem"
    key.write_text("file-key")
    settings = Settings(
        _env_file=None,
        github_app_private_key="inline-key",
        github_app_private_key_path=str(key),
        auth_jwt_secret="test-secret-that-is-long-enough-32",  # noqa: S106 - test value
    )
    assert settings.github_private_key() == "inline-key"


def test_an_unreadable_key_file_means_no_key(tmp_path) -> None:
    """A container-only path must not break host tools (tests, scripts); the App just is not built."""
    settings = Settings(
        _env_file=None,
        github_app_private_key_path=str(tmp_path / "missing.pem"),
        auth_jwt_secret="test-secret-that-is-long-enough-32",  # noqa: S106 - test value
    )
    assert settings.github_private_key() is None


def test_enabling_github_requires_the_key_and_secret() -> None:
    with pytest.raises(ValueError, match="GITHUB_APP_PRIVATE_KEY"):
        Settings(
            _env_file=None,
            github_enabled=True,
            github_app_id=1,
            github_app_slug="octopoda-backend",
            github_webhook_secret="secret",  # noqa: S106 - test value
            auth_jwt_secret="test-secret-that-is-long-enough-32",  # noqa: S106 - test value
        )

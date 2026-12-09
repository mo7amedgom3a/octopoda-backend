"""The client catalog is data: it must stay complete, parseable and consistent with the docs."""

import json
import re
from pathlib import Path

from app.modules.mcp.domain.clients import CLIENTS, DEFAULT_SETUP_SCOPES, SCOPE_INFO
from app.modules.mcp.domain.value_objects import TOOL_SCOPES

REPO_ROOT = Path(__file__).resolve().parents[3]
PLACEHOLDER = re.compile(r"\{([a-z]+)\}")
KNOWN_PLACEHOLDERS = {"endpoint", "token"}


def test_client_keys_are_unique_and_non_empty() -> None:
    keys = [client.key for client in CLIENTS]
    assert len(keys) == len(set(keys))
    assert len(keys) >= 8
    for client in CLIENTS:
        assert client.name and client.summary and client.snippets
        assert client.kind in {"cli", "ide", "hosted"}
        assert client.auth == "token"


def test_every_client_has_a_docs_page_in_the_repository() -> None:
    for client in CLIENTS:
        path = REPO_ROOT / client.docs_path
        assert path.is_file(), f"{client.key}: missing {client.docs_path}"


def test_snippets_only_use_known_placeholders() -> None:
    for client in CLIENTS:
        for snippet in client.snippets:
            found = set(PLACEHOLDER.findall(snippet.code))
            assert found <= KNOWN_PLACEHOLDERS, f"{client.key}: unknown placeholder in {snippet.label}"
            assert snippet.language in {"bash", "json", "toml", "text"}


def test_token_and_endpoint_are_present_where_they_matter() -> None:
    for client in CLIENTS:
        joined = "\n".join(snippet.code for snippet in client.snippets)
        assert "{endpoint}" in joined, f"{client.key}: no endpoint placeholder"
        if client.key in {"claude-code", "cursor", "opencode", "codex", "claude-web", "curl"}:
            assert "{token}" in joined, f"{client.key}: no token placeholder"
        if client.key == "vscode":
            # VS Code asks for the token through a password input instead of a literal placeholder.
            assert "${input:octopoda-token}" in joined


def test_json_snippets_are_valid_json_after_substitution() -> None:
    for client in CLIENTS:
        for snippet in client.snippets:
            if snippet.language != "json":
                continue
            rendered = snippet.code.replace("{endpoint}", "https://example.test/v1/mcp").replace(
                "{token}", "oct_abcdefgh_secret"
            )
            json.loads(rendered)  # raises on a typo in the sample config


def test_every_tool_scope_has_setup_copy() -> None:
    assert set(TOOL_SCOPES.values()) <= set(SCOPE_INFO)
    for scope in DEFAULT_SETUP_SCOPES:
        assert scope in SCOPE_INFO
    for label, description in SCOPE_INFO.values():
        assert label and description


def test_docs_are_linked_from_the_index() -> None:
    index = (REPO_ROOT / "docs/mcp/README.md").read_text()
    for client in CLIENTS:
        name = client.docs_path.rsplit("/", 1)[-1]
        assert f"({name})" in index, f"{client.key}: {name} is not linked from docs/mcp/README.md"

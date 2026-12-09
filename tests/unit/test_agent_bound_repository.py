"""Agents read the architecture's bound repository through the GitHub App (G1)."""

from __future__ import annotations

import pytest

from app.modules.agents.adapters.bound_repository_adapter import describe_snapshot
from app.modules.agents.testing import harness
from app.modules.agents.testing.fakes import FakeBackends
from app.modules.git_integration.ports.inbound import BoundRepositorySnapshot
from app.shared.repo_inventory import detect_inventory

FILES = {
    "README.md": "# Oud Store\nFlask shop on MySQL.",
    "requirements.txt": "flask\npymysql\n",
    "app.py": "app = Flask(__name__)\n" * 400,  # long: excerpted
    "deploy/stack.yaml": (
        'AWSTemplateFormatVersion: "2010-09-09"\nResources:\n  B:\n    Type: AWS::S3::Bucket\n'
    ),
    ".github/workflows/ci.yml": "on: push\n",
}


def _snapshot() -> BoundRepositorySnapshot:
    tree = (*FILES, "static/site.css")
    return BoundRepositorySnapshot(
        full_name="acme/private-store",
        branch="main",
        commit_sha="a" * 40,
        root_path=".",
        provider="github",
        tree=tree,
        files=dict(FILES),
        inventory=detect_inventory(tree, FILES).to_dict(),
    )


def test_snapshot_is_described_like_the_public_inspector_with_iac_excerpts() -> None:
    described = describe_snapshot(_snapshot())
    assert described["source"] == "bound"
    assert described["url"] == "https://github.com/acme/private-store"
    assert described["commitSha"] == "a" * 40
    paths = [item["path"] for item in described["files"]]
    assert paths[0] == "README.md"
    assert "deploy/stack.yaml" in paths  # non-Terraform IaC is design input
    assert ".github/workflows/ci.yml" not in described["paths"]  # dot-paths hidden from the model
    assert sum(len(item["content"]) for item in described["files"]) <= 8_000
    assert described["profile"]["frameworks"] == ["Flask"]
    assert described["inventory"]["stacks"][0]["type"] == "cloudformation"
    assert described["primaryLanguage"] == "Python"


@pytest.mark.asyncio
async def test_tool_reads_the_bound_repository_without_a_url() -> None:
    rig = harness(FakeBackends(bound_result=describe_snapshot(_snapshot())))
    result = await rig.tools.call("inspect_github_repository")
    assert result["fullName"] == "acme/private-store"
    assert result["source"] == "bound"


@pytest.mark.asyncio
async def test_a_url_naming_the_bound_repository_uses_the_app_others_use_the_public_reader() -> None:
    public = {"fullName": "other/public", "files": [], "profile": {}}
    rig = harness(FakeBackends(bound_result=describe_snapshot(_snapshot()), repository_result=public))
    bound = await rig.tools.call("inspect_github_repository", url="https://github.com/Acme/private-store")
    assert bound["source"] == "bound"
    other = await rig.tools.call("inspect_github_repository", url="https://github.com/other/public")
    assert other["fullName"] == "other/public"


@pytest.mark.asyncio
async def test_no_url_and_nothing_bound_is_a_clear_error() -> None:
    rig = harness(FakeBackends())
    result = await rig.tools.call("inspect_github_repository")
    assert result["error"]["code"] == "OCTO_AGENT_404_REPOSITORY"

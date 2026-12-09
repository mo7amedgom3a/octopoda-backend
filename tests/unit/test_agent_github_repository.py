"""Public GitHub inspection is bounded, read-only, and available to both runtimes."""

from __future__ import annotations

import base64

import httpx
import pytest

from app.modules.agents.infrastructure.github_repository import GitHubRepositoryInspector
from app.modules.agents.mock.runtime import MockRuntime
from app.modules.agents.ports.outbound import AgentRequest
from app.modules.agents.testing import harness
from app.modules.agents.testing.fakes import FakeBackends


def _encoded(value: str) -> str:
    encoded = base64.b64encode(value.encode()).decode()
    return "\n".join(encoded[index : index + 60] for index in range(0, len(encoded), 60))


@pytest.mark.asyncio
async def test_inspector_reads_project_files_and_detects_the_application_stack() -> None:
    contents = {
        "README.md": (
            "# Oud Store\nA Flask and PyMySQL store using MySQL 8 and Docker Compose. "
            "Next, run the app locally."
        ),
        "docker-compose.yml": "services:\n  db:\n    image: mysql:8.0\n",
        "requirements.txt": "Flask==3.1.3\nPyMySQL==1.2.4\n",
        "app.py": "app = Flask(__name__)\n",
    }

    def respond(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/git/trees/main"):
            tree = [
                {"path": filename, "type": "blob", "size": len(value)} for filename, value in contents.items()
            ]
            tree += [
                {"path": ".env.example", "type": "blob", "size": 20},
                {"path": "images/photo.jpg", "type": "blob", "size": 200_000},
            ]
            return httpx.Response(200, json={"tree": tree})
        if "/contents/" in path:
            filename = path.rsplit("/", 1)[-1]
            return httpx.Response(
                200,
                json={"encoding": "base64", "content": _encoded(contents[filename])},
            )
        return httpx.Response(
            200,
            json={
                "full_name": "AymanMahmoud33/dar-al-oud-store",
                "description": "Madinah online store",
                "default_branch": "main",
                "language": "Python",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await GitHubRepositoryInspector(client).inspect(
            "https://github.com/AymanMahmoud33/dar-al-oud-store."
        )

    assert result["fullName"] == "AymanMahmoud33/dar-al-oud-store"
    assert result["profile"]["technologies"] == ["Flask", "MySQL", "Docker Compose"]
    assert result["profile"]["assetDirectories"] == ["images/"]
    assert {item["path"] for item in result["files"]} == set(contents)
    assert all(".env" not in item["path"] for item in result["files"])
    assert all(len(item["content"]) <= 2_500 for item in result["files"])
    # the tree's shape comes back too (for the model and the requirement questions), never dot-paths
    assert set(contents) <= set(result["paths"])
    assert not any(part.startswith(".") for path in result["paths"] for part in path.split("/"))


@pytest.mark.asyncio
async def test_inspector_rejects_non_github_urls_without_network_requests() -> None:
    def fail_if_called(_request: httpx.Request) -> httpx.Response:
        pytest.fail("invalid URL must be rejected before making a request")

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail_if_called)) as client:
        result = await GitHubRepositoryInspector(client).inspect("https://example.com/owner/repo")

    assert result["error"]["code"] == "OCTO_AGENT_422_REPOSITORY_URL"


@pytest.mark.asyncio
async def test_mock_planner_uses_github_analysis_for_a_three_tier_proposal() -> None:
    repository = {
        "fullName": "AymanMahmoud33/dar-al-oud-store",
        "url": "https://github.com/AymanMahmoud33/dar-al-oud-store",
        "files": [{"path": "README.md", "content": "# Flask/MySQL store"}],
        "profile": {
            "overview": "Flask storefront with MySQL and static images.",
            "technologies": ["Flask", "MySQL", "Docker Compose"],
            "frameworks": ["Flask"],
            "databases": ["MySQL"],
            "assetDirectories": ["images/"],
        },
    }
    rig = harness(FakeBackends(repository_result=repository))
    outcome = await MockRuntime().run(
        AgentRequest(
            agent="planner",
            text=(
                "Make a three-tier architecture for this project "
                '"https://github.com/AymanMahmoud33/dar-al-oud-store"'
            ),
            architecture="dar-al-oud",
        ),
        rig.tools,
        rig.emit,
    )

    assert outcome.proposal_id is not None
    assert outcome.sources == [{"title": repository["fullName"], "url": repository["url"]}]
    assert outcome.report["repository"]["technologies"] == ["Flask", "MySQL", "Docker Compose"]
    assert "Repository analysis" in outcome.reply
    assert any(call["tool"] == "inspect_github_repository" for call in rig.emit.tool_calls)
    ops = rig.fake.proposals[0]["ops"]
    kinds = {op["component"]["kind"] for op in ops if op["op"] == "component.add"}
    assert {
        "aws_apigatewayv2_api",
        "aws_lambda_function",
        "aws_rds_cluster",
        "aws_rds_cluster_instance",
        "aws_s3_bucket",
        "aws_cloudfront_distribution",
    } <= kinds
    assert "aws_db_instance" not in kinds
    # The mock cannot pause to ask, so it designs to the recommended answers and says so.
    assert outcome.report["requirements"]["assumed"] is True
    assert outcome.report["requirements"]["sizing"]["tier"] == "lean"
    assert "I assumed" in outcome.reply
    cluster = next(op["component"] for op in ops if op.get("component", {}).get("kind") == "aws_rds_cluster")
    scaling = cluster["overrides"]["serverlessv2_scaling_configuration"][0]
    assert scaling["min_capacity"] == 0.0 and scaling["seconds_until_auto_pause"] == 300
    edge_intents = {op["edge"]["intent"] for op in ops if op["op"] == "edge.add"}
    assert {"routes_to", "reads_writes", "egress_to"} <= edge_intents

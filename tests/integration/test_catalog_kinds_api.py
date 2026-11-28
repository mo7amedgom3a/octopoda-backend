"""Kinds API against the seeded catalog (skipped when the catalog has no kinds).

Seed with: ``uv run python -m scripts.seed_catalog``.
"""

import asyncio
from collections.abc import Iterator

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.main import create_app


def _catalog_has_kinds() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                return bool(
                    (
                        await conn.execute(sa.text("SELECT EXISTS (SELECT 1 FROM catalog.resource_types)"))
                    ).scalar()
                )
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _catalog_has_kinds(), reason="catalog not seeded")


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    with TestClient(create_app()) as c:  # runs lifespan → DB engine
        yield c


def test_list_kinds_is_a_light_summary(client: TestClient) -> None:
    res = client.get("/v1/catalog/kinds", params={"limit": 100})
    assert res.status_code == 200
    body = res.json()
    assert len(body["data"]) >= 18
    first = body["data"][0]
    assert first["typeKey"].startswith("aws_")
    assert first["iconUrl"].startswith("https://")
    assert first["iconUrl"].endswith(".svg")
    assert "jsonSchema" not in first  # summaries stay small
    assert first["shape"] in {"container", "node", "hybrid"}


def test_get_kind_returns_the_full_contract(client: TestClient) -> None:
    res = client.get("/v1/catalog/kinds/aws_lambda_function")
    assert res.status_code == 200
    body = res.json()
    assert body["typeKey"] == "aws_lambda_function"
    assert body["requiredAttrs"] == ["function_name", "role"]
    assert body["shape"] == "node"
    assert body["iconUrl"].startswith("https://")
    assert body["jsonSchema"]["type"] == "object"
    assert body["jsonSchema"]["additionalProperties"] is False
    assert "memory_size" in body["jsonSchema"]["properties"]
    assert body["defaults"]["memory_size"] == 512
    assert body["allowedParents"] == ["aws_subnet"]
    assert set(body["companions"]) == {"aws_cloudwatch_log_group", "aws_iam_role"}
    directions = {(c["direction"], c["kind"]) for c in body["connections"]}
    assert ("outbound", "aws_s3_bucket") in directions
    assert ("inbound", "aws_sqs_queue") in directions


def test_unknown_kind_is_404_with_a_stable_code(client: TestClient) -> None:
    res = client.get("/v1/catalog/kinds/aws_nope")
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "OCTO_CATALOG_KIND_NOT_FOUND"


def test_filter_by_shape(client: TestClient) -> None:
    res = client.get("/v1/catalog/kinds", params={"shape": "container"})
    assert res.status_code == 200
    keys = {item["typeKey"] for item in res.json()["data"]}
    assert {"aws_vpc", "aws_subnet"} <= keys
    assert "aws_lambda_function" not in keys


def test_cursor_pagination(client: TestClient) -> None:
    first = client.get("/v1/catalog/kinds", params={"limit": 2}).json()
    assert len(first["data"]) == 2
    assert first["nextCursor"]
    second = client.get("/v1/catalog/kinds", params={"limit": 2, "cursor": first["nextCursor"]}).json()
    assert len(second["data"]) == 2
    assert {item["typeKey"] for item in first["data"]}.isdisjoint(
        {item["typeKey"] for item in second["data"]}
    )


def test_search(client: TestClient) -> None:
    res = client.get("/v1/catalog/kinds", params={"q": "lambda"})
    assert res.status_code == 200
    keys = {item["typeKey"] for item in res.json()["data"]}
    assert keys == {"aws_lambda_function"}

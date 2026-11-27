"""Icons API against the synced catalog (skipped when the DB or the icon catalog is absent).

Populate with: ``uv run python -m scripts.sync_icons``.
"""

import asyncio
from collections.abc import Iterator

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.main import create_app


def _catalog_has_icons() -> bool:
    async def check() -> bool:
        engine = create_async_engine(get_settings().database_url)
        try:
            async with engine.connect() as conn:
                query = sa.text("SELECT EXISTS (SELECT 1 FROM catalog.icons)")
                return bool((await conn.execute(query)).scalar())
        except Exception:  # noqa: BLE001 - any failure means "not available"
            return False
        finally:
            await engine.dispose()

    return asyncio.run(check())


pytestmark = pytest.mark.skipif(not _catalog_has_icons(), reason="catalog.icons not synced")


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    with TestClient(create_app()) as c:  # runs lifespan → DB engine
        yield c


def test_get_icon_by_key(client: TestClient) -> None:
    res = client.get("/v1/catalog/icons/aws/service/compute/amazon-ec2")
    assert res.status_code == 200
    body = res.json()
    assert body["name"] == "Amazon EC2"
    assert body["iconSet"] == "service"
    assert body["prefix"] == "icons/aws/2026-07-31/service/compute/amazon-ec2/"
    assert [v["size"] for v in body["variants"]] == [16, 32, 48, 64]
    assert body["variants"][-1]["objectKey"].endswith("/64.svg")


def test_list_filters_and_paginates(client: TestClient) -> None:
    first = client.get("/v1/catalog/icons", params={"set": "group", "limit": 5}).json()
    assert len(first["data"]) == 5
    assert all(i["iconSet"] == "group" for i in first["data"])
    assert first["nextCursor"] == first["data"][-1]["key"]
    second = client.get(
        "/v1/catalog/icons", params={"set": "group", "limit": 5, "cursor": first["nextCursor"]}
    ).json()
    assert second["data"][0]["key"] > first["data"][-1]["key"]


def test_unknown_icon_is_404(client: TestClient) -> None:
    res = client.get("/v1/catalog/icons/aws/service/nope")
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "OCTO_CATALOG_ICON_NOT_FOUND"

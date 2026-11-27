from fastapi.testclient import TestClient

from app.core.ids import IdPrefix, new_id
from app.core.module_registry import MODULE_NAMES, load_modules


def test_health_returns_ok(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_every_module_is_registered() -> None:
    assert [spec.name for spec in load_modules()] == list(MODULE_NAMES)


def test_prefixed_ids() -> None:
    assert new_id(IdPrefix.COMPONENT).startswith("cmp_")

"""Shared pytest fixtures."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


@pytest.fixture
def client() -> Iterator[TestClient]:
    # No lifespan: unit tests must not need Postgres/Redis/Temporal.
    app = create_app(Settings(environment="test"))
    yield TestClient(app)

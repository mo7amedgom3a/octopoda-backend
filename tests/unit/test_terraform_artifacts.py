"""Artifact storage: R2 first, S3 as the fallback, the filesystem when neither is configured."""

import asyncio
from pathlib import Path

import pytest

from app.core.config import Settings
from app.modules.terraform.infrastructure.artifacts import ArtifactStoreAdapter
from app.modules.terraform.ports.outbound import ArtifactRef

R2_ENDPOINT = "https://example.r2.cloudflarestorage.com"


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "environment": "test",
        "artifacts_dir": str(tmp_path),
        "s3_endpoint_url": None,
        "r2_endpoint_url": None,
        "r2_access_key_id": None,
        "r2_secret_access_key": None,
        "r2_artifacts_bucket": None,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def _r2_settings(tmp_path: Path, **overrides: object) -> Settings:
    return _settings(
        tmp_path,
        r2_endpoint_url=R2_ENDPOINT,
        r2_access_key_id="key",
        r2_secret_access_key="secret",  # noqa: S106 - fake credential for offline presigning
        **overrides,
    )


def test_local_backend_round_trips(tmp_path: Path) -> None:
    store = ArtifactStoreAdapter(_settings(tmp_path))

    assert store.backend == "local"
    assert store.remote is False
    ref = asyncio.run(store.put("exports/x/module.zip", b"zip-bytes"))
    assert ref.uri.startswith("file://")
    assert ref.sha256
    assert asyncio.run(store.read(ref.uri)) == b"zip-bytes"
    assert asyncio.run(store.signed_url(ref, ttl_seconds=60)) is None


def test_local_json_round_trip(tmp_path: Path) -> None:
    store = ArtifactStoreAdapter(_settings(tmp_path))
    ref = asyncio.run(store.put_json("imports/job/plan.json", {"format_version": "1.2"}))

    assert asyncio.run(store.read_json(ref.uri)) == {"format_version": "1.2"}


def test_a_key_cannot_escape_the_artifact_root(tmp_path: Path) -> None:
    store = ArtifactStoreAdapter(_settings(tmp_path))

    with pytest.raises(ValueError, match="escapes"):
        asyncio.run(store.put("../outside.zip", b"x"))


def test_r2_is_preferred_and_reuses_the_assets_bucket(tmp_path: Path) -> None:
    store = ArtifactStoreAdapter(_r2_settings(tmp_path))

    assert store.backend == "r2"
    assert store.remote is True
    ref = ArtifactRef(
        uri="r2://octopoda-catalog-assets/exports/x/module.zip",
        key="exports/x/module.zip",
        size_bytes=1,
        sha256="0" * 64,
    )
    url = asyncio.run(store.signed_url(ref, ttl_seconds=60))
    assert url is not None
    assert "octopoda-catalog-assets" in url
    assert "X-Amz-Signature" in url


def test_a_dedicated_artifacts_bucket_is_used_when_configured(tmp_path: Path) -> None:
    store = ArtifactStoreAdapter(_r2_settings(tmp_path, r2_artifacts_bucket="octopoda-artifacts"))
    ref = ArtifactRef(
        uri="r2://octopoda-artifacts/exports/x/module.zip",
        key="exports/x/module.zip",
        size_bytes=1,
        sha256="0" * 64,
    )

    url = asyncio.run(store.signed_url(ref, ttl_seconds=60))
    assert url is not None and "octopoda-artifacts" in url


def test_r2_wins_over_s3_when_both_are_configured(tmp_path: Path) -> None:
    store = ArtifactStoreAdapter(_r2_settings(tmp_path, s3_endpoint_url="http://localhost:4566"))

    assert store.backend == "r2"


def test_s3_is_the_fallback(tmp_path: Path) -> None:
    store = ArtifactStoreAdapter(_settings(tmp_path, s3_endpoint_url="http://localhost:4566"))

    assert store.backend == "s3"
    ref = ArtifactRef(
        uri="s3://octopoda-artifacts/exports/x/module.zip",
        key="exports/x/module.zip",
        size_bytes=1,
        sha256="0" * 64,
    )
    url = asyncio.run(store.signed_url(ref, ttl_seconds=60))
    assert url is not None and "X-Amz-Signature" in url


def test_a_uri_from_another_backend_is_not_read(tmp_path: Path) -> None:
    store = ArtifactStoreAdapter(_settings(tmp_path))

    assert asyncio.run(store.read("r2://bucket/key")) is None

"""Artifact storage for raw scanner output: R2 → S3/LocalStack → local files.

The terraform module has a similar adapter for plans/bundles; evidence deliberately keeps its own
small store so its artifact policy (sanitized JSON only) stays local to the module. Remote objects
are served through short-lived presigned URLs; local objects are streamed by the API.
"""

import asyncio
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.core.config import Settings
from app.core.storage import r2, s3
from app.modules.evidence.ports.outbound import ArtifactRef

_LOCAL = "file"
_R2 = "r2"
_S3 = "s3"
_REMOTE = frozenset({_R2, _S3})


@dataclass(frozen=True, slots=True)
class _Backend:
    client: Any
    bucket: str
    scheme: str


class EvidenceArtifactStore:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._backend = _backend(settings)
        self._root = Path(settings.artifacts_dir).resolve()

    @property
    def backend(self) -> str:
        return self._backend.scheme if self._backend is not None else "local"

    async def put(self, key: str, data: bytes, *, content_type: str = "application/json") -> ArtifactRef:
        digest = hashlib.sha256(data).hexdigest()
        name = Path(key).name
        if self._backend is not None:
            await asyncio.to_thread(
                s3.put_bytes, self._backend.client, self._backend.bucket, key, data, content_type=content_type
            )
            return ArtifactRef(
                name=name,
                uri=f"{self._backend.scheme}://{self._backend.bucket}/{key}",
                key=key,
                sha256=digest,
                size_bytes=len(data),
            )
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, data)
        return ArtifactRef(
            name=name,
            uri=f"{_LOCAL}://{path}",
            key=key,
            sha256=digest,
            size_bytes=len(data),
        )

    async def read(self, ref: ArtifactRef) -> bytes | None:
        parsed = urlparse(ref.uri)
        if parsed.scheme in _REMOTE:
            if self._backend is None or parsed.scheme != self._backend.scheme:
                return None
            key = parsed.path.lstrip("/")
            return await asyncio.to_thread(s3.get_bytes, self._backend.client, self._backend.bucket, key)
        if parsed.scheme == _LOCAL:
            path = Path(parsed.path)
            return await asyncio.to_thread(_read_local, path)
        return None

    async def signed_url(self, ref: ArtifactRef, *, ttl_seconds: int) -> str | None:
        if self._backend is None or not ref.uri.startswith(f"{self._backend.scheme}://"):
            return None
        return await asyncio.to_thread(
            s3.presigned_url,
            self._backend.client,
            self._backend.bucket,
            ref.key,
            ttl_seconds=ttl_seconds,
        )

    def _path(self, key: str) -> Path:
        candidate = (self._root / key).resolve()
        if not candidate.is_relative_to(self._root):
            raise ValueError(f"artifact key escapes the artifact root: {key!r}")
        return candidate


def _read_local(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


def _backend(settings: Settings) -> _Backend | None:
    if r2.r2_enabled(settings):
        bucket = settings.r2_artifacts_bucket or settings.r2_assets_bucket
        return _Backend(client=r2.r2_client(settings), bucket=bucket, scheme=_R2)
    if s3.s3_enabled(settings):
        return _Backend(client=s3.s3_client(settings), bucket=settings.s3_bucket, scheme=_S3)
    return None


__all__ = ["EvidenceArtifactStore"]

"""Artifact storage: Cloudflare R2 first, then S3/LocalStack, then the local filesystem.

The exporter and the import job both write here. One adapter (instead of the job knowing about
boto3) keeps three deployments honest:

- **R2** (S3-compatible) when the Cloudflare credentials are present — ``R2_ARTIFACTS_BUCKET``
  when set, else the existing assets bucket (keys are namespaced: ``icons/`` vs
  ``imports/``/``exports/``);
- **S3/LocalStack** when ``S3_ENDPOINT_URL`` is set and R2 is not;
- **local filesystem** otherwise, so tests and `make dev` need no object storage at all.

Remote objects are served as short-lived presigned URLs; local ones are streamed by the API.
"""

import asyncio
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.core.config import Settings
from app.core.storage import r2, s3
from app.modules.terraform.ports.outbound import ArtifactRef

_LOCAL_SCHEME = "file"
_R2_SCHEME = "r2"
_S3_SCHEME = "s3"
_REMOTE_SCHEMES = frozenset({_R2_SCHEME, _S3_SCHEME})


@dataclass(frozen=True, slots=True)
class _Backend:
    client: Any
    bucket: str
    scheme: str


class ArtifactStoreAdapter:
    """``ArtifactStore`` over R2 (preferred), S3 or a local directory."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._backend = _backend(settings)
        self._root = Path(settings.artifacts_dir).resolve()

    @property
    def enabled(self) -> bool:
        return True

    @property
    def remote(self) -> bool:
        return self._backend is not None

    @property
    def backend(self) -> str:
        """``r2`` | ``s3`` | ``local`` — reported in diagnostics and tests."""
        return self._backend.scheme if self._backend is not None else "local"

    async def put(self, key: str, data: bytes, *, content_type: str = "application/zip") -> ArtifactRef:
        digest = hashlib.sha256(data).hexdigest()
        if self._backend is not None:
            await asyncio.to_thread(
                s3.put_bytes,
                self._backend.client,
                self._backend.bucket,
                key,
                data,
                content_type=content_type,
            )
            return ArtifactRef(
                uri=f"{self._backend.scheme}://{self._backend.bucket}/{key}",
                key=key,
                size_bytes=len(data),
                sha256=digest,
            )
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, data)
        return ArtifactRef(uri=f"{_LOCAL_SCHEME}://{path}", key=key, size_bytes=len(data), sha256=digest)

    async def put_json(self, key: str, payload: dict[str, Any]) -> ArtifactRef:
        data = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return await self.put(key, data, content_type="application/json")

    async def read(self, uri: str) -> bytes | None:
        parsed = urlparse(uri)
        if parsed.scheme in _REMOTE_SCHEMES:
            if self._backend is None or parsed.scheme != self._backend.scheme:
                return None
            key = parsed.path.lstrip("/")
            return await asyncio.to_thread(s3.get_bytes, self._backend.client, self._backend.bucket, key)
        if parsed.scheme == _LOCAL_SCHEME:
            return await asyncio.to_thread(_read_local, Path(parsed.path))
        return None

    async def read_json(self, uri: str) -> dict[str, Any] | None:
        data = await self.read(uri)
        return json.loads(data) if data is not None else None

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
        if not candidate.is_relative_to(self._root):  # path traversal guard (invariants)
            raise ValueError(f"artifact key escapes the artifact root: {key!r}")
        return candidate


def _backend(settings: Settings) -> _Backend | None:
    """R2 wins over S3: a deployment that has both configured is moving artifacts to R2."""
    if r2.r2_enabled(settings):
        bucket = settings.r2_artifacts_bucket or settings.r2_assets_bucket
        return _Backend(client=r2.r2_client(settings), bucket=bucket, scheme=_R2_SCHEME)
    if s3.s3_enabled(settings):
        return _Backend(client=s3.s3_client(settings), bucket=settings.s3_bucket, scheme=_S3_SCHEME)
    return None


def _read_local(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


__all__ = ["ArtifactStoreAdapter"]

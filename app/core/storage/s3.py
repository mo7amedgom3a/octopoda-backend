"""S3 (LocalStack) client: the fallback object store when Cloudflare R2 is not configured.

The terraform artifact store prefers R2 (``core/storage/r2.py``) because the project already owns
that account; this client keeps LocalStack usable for a self-contained demo. ``S3_ENDPOINT_URL``
unset means no S3: the module then stores bundles under ``ARTIFACTS_DIR`` (or keeps a plan in
memory).
"""

from collections.abc import Mapping
from typing import Any

import boto3
from botocore.config import Config

from app.core.config import Settings


def s3_enabled(settings: Settings) -> bool:
    return bool(settings.s3_endpoint_url)


def s3_client(settings: Settings) -> Any:
    if not settings.s3_endpoint_url:
        raise RuntimeError("S3 is not configured: set S3_ENDPOINT_URL and S3_BUCKET")
    # LocalStack accepts any credentials; a real deployment uses the task role. Explicit keys keep
    # the local path deterministic and never upload anything from a developer's environment.
    return boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        region_name=settings.aws_region,
        aws_access_key_id="test" if _is_local(settings) else None,
        aws_secret_access_key="test" if _is_local(settings) else None,
        config=Config(signature_version="s3v4", retries={"max_attempts": 3, "mode": "standard"}),
    )


def _is_local(settings: Settings) -> bool:
    endpoint = settings.s3_endpoint_url or ""
    return any(host in endpoint for host in ("localhost", "127.0.0.1", "localstack"))


def put_bytes(client: Any, bucket: str, key: str, data: bytes, *, content_type: str) -> str:
    client.put_object(Bucket=bucket, Key=key, Body=data, ContentType=content_type)
    return key


def get_bytes(client: Any, bucket: str, key: str) -> bytes:
    response = client.get_object(Bucket=bucket, Key=key)
    body: bytes = response["Body"].read()
    return body


def presigned_url(client: Any, bucket: str, key: str, *, ttl_seconds: int) -> str:
    url: str = client.generate_presigned_url(
        "get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=ttl_seconds
    )
    return url


def metadata(*, content_type: str, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    headers = {"content-type": content_type}
    headers.update(extra or {})
    return headers


__all__ = [
    "get_bytes",
    "metadata",
    "presigned_url",
    "put_bytes",
    "s3_client",
    "s3_enabled",
]

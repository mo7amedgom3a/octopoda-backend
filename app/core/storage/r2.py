"""Cloudflare R2 (S3-compatible) client for public catalog assets such as icons.

R2 speaks the S3 API: boto3 works with R2's endpoint, region ``auto`` and SigV4. Public reads go
through the CDN URL (``ASSETS_CDN_BASE_URL``), never through this client.
"""

from typing import Any

import boto3
from botocore.config import Config

from app.core.config import Settings


class R2NotConfiguredError(RuntimeError):
    pass


def r2_enabled(settings: Settings) -> bool:
    """True when the S3-compatible credentials for R2 are present."""
    return bool(settings.r2_endpoint_url and settings.r2_access_key_id and settings.r2_secret_access_key)


def r2_client(settings: Settings) -> Any:
    if not (settings.r2_endpoint_url and settings.r2_access_key_id and settings.r2_secret_access_key):
        raise R2NotConfiguredError(
            "R2 is not configured: set R2_API_ENDPOINT, CLOUDFLARE_R2_ACCESS_KEY_ID and "
            "CLOUDFLARE_SECRET_ACCESS_KEY"
        )
    return boto3.client(
        "s3",
        endpoint_url=settings.r2_endpoint_url,
        aws_access_key_id=settings.r2_access_key_id,
        aws_secret_access_key=settings.r2_secret_access_key.get_secret_value(),
        region_name="auto",
        config=Config(signature_version="s3v4", retries={"max_attempts": 5, "mode": "standard"}),
    )


def public_url(settings: Settings, object_key: str) -> str | None:
    """CDN URL for an object, or None until ``ASSETS_CDN_BASE_URL`` is configured."""
    if not settings.assets_cdn_base_url:
        return None
    return f"{settings.assets_cdn_base_url.rstrip('/')}/{object_key.lstrip('/')}"

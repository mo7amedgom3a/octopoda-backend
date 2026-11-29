"""Provision the Cloudflare R2 buckets (idempotent): public assets and private artifacts.

    uv run python -m scripts.r2_provision            # create/verify buckets, r2.dev, CORS
    uv run python -m scripts.r2_provision --check    # read-only: print current state

Steps:
1. Create bucket ``R2_ASSETS_BUCKET`` (default ``octopoda-catalog-assets``) if missing.
2. Enable the bucket's public ``r2.dev`` URL (development CDN; swap for a custom domain later by
   changing ``ASSETS_CDN_BASE_URL`` only).
3. Set CORS so browsers can fetch icons cross-origin (needed by the canvas PNG/SVG export).
4. When ``R2_ARTIFACTS_BUCKET`` is set, create that bucket too (`--private` note below): plans and
   export bundles get their own **private** bucket, with no r2.dev domain and no CORS. Unset, the
   terraform module reuses the assets bucket under the ``imports/`` and ``exports/`` prefixes.

Prints the public assets base URL to put in ``ASSETS_CDN_BASE_URL``.
Uses the Cloudflare API token from settings; never prints secrets.

If the token cannot manage R2 (``403 Authentication error``), the script falls back to the S3
credentials for ``--check`` and prints the ``wrangler`` command for creation:

    npx wrangler r2 bucket create octopoda-artifacts
"""

import argparse
import sys
from typing import Any

import httpx
from botocore.exceptions import ClientError

from app.core.config import Settings, get_settings
from app.core.storage.r2 import r2_client

API = "https://api.cloudflare.com/client/v4"
CORS_RULES = {
    "rules": [
        {
            "allowed": {"origins": ["*"], "methods": ["GET", "HEAD"], "headers": ["*"]},
            "exposeHeaders": ["ETag", "Content-Length", "Content-Type"],
            "maxAgeSeconds": 86400,
        }
    ]
}


class CloudflareError(RuntimeError):
    pass


def _call(client: httpx.Client, method: str, path: str, **kwargs: Any) -> Any:
    response = client.request(method, path, **kwargs)
    body = response.json()
    if not body.get("success", False):
        errors = "; ".join(f"{e.get('code')}: {e.get('message')}" for e in body.get("errors", []))
        raise CloudflareError(f"{method} {path} failed ({response.status_code}): {errors}")
    return body.get("result")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--check", action="store_true", help="read-only: show current state")
    parser.add_argument("--location", default="eeur", help="R2 location hint for a new bucket")
    args = parser.parse_args()

    settings = get_settings()
    if not (settings.cloudflare_account_id and settings.cloudflare_api_token):
        print("ACCOUNT_ID and CLOUDFLARE_API_TOKEN must be set", file=sys.stderr)
        return 2
    bucket = settings.r2_assets_bucket
    artifacts = settings.r2_artifacts_bucket or bucket

    try:
        return _provision(
            settings, bucket=bucket, artifacts=artifacts, check=args.check, location=args.location
        )
    except CloudflareError as exc:
        if "403" not in str(exc) and "Authentication error" not in str(exc):
            raise
        print(f"Cloudflare API: {exc}", file=sys.stderr)
        print(
            "This token cannot manage R2; checking buckets with the S3 credentials instead.",
            file=sys.stderr,
        )
        print(
            f"Create a missing bucket with:\n  npx wrangler r2 bucket create {artifacts}",
            file=sys.stderr,
        )
        return _check_with_s3(settings)


def _provision(settings: Settings, *, bucket: str, artifacts: str, check: bool, location: str) -> int:
    if settings.cloudflare_api_token is None:
        raise CloudflareError("CLOUDFLARE_API_TOKEN is not set")
    base = f"/accounts/{settings.cloudflare_account_id}/r2/buckets"
    headers = {"Authorization": f"Bearer {settings.cloudflare_api_token.get_secret_value()}"}
    missing = False
    with httpx.Client(base_url=API, headers=headers, timeout=30) as client:
        names = {b["name"] for b in _call(client, "GET", base).get("buckets", [])}
        targets = [(bucket, False)] if artifacts == bucket else [(bucket, False), (artifacts, True)]
        for name, private in targets:
            if name in names:
                print(f"bucket {name}: exists" + (" (private)" if private else ""))
                continue
            if check:
                print(f"bucket {name}: missing")
                missing = True
                continue
            _call(client, "POST", base, json={"name": name, "locationHint": location})
            print(f"bucket {name}: created ({location})" + (" (private)" if private else ""))
        if missing:
            return 1

        managed = _call(client, "GET", f"{base}/{bucket}/domains/managed")
        if not managed.get("enabled") and not check:
            managed = _call(client, "PUT", f"{base}/{bucket}/domains/managed", json={"enabled": True})
        print(f"r2.dev public access: {'enabled' if managed.get('enabled') else 'disabled'}")

        if not check:
            _call(client, "PUT", f"{base}/{bucket}/cors", json=CORS_RULES)
        try:
            cors = _call(client, "GET", f"{base}/{bucket}/cors")
            print(f"cors rules: {len(cors.get('rules', []))}")
        except CloudflareError as exc:
            print(f"cors rules: none ({exc})")

        if managed.get("enabled") and managed.get("domain"):
            url = f"https://{managed['domain']}"
            print(f"\nASSETS_CDN_BASE_URL={url}")
            if settings.assets_cdn_base_url != url:
                print("→ set this in .env (the catalog stores object keys only)")
    return 0


def _check_with_s3(settings: Settings) -> int:
    """Read-only existence check with the R2 S3 credentials (no Cloudflare API permission)."""
    if not settings.r2_endpoint_url or not settings.r2_access_key_id:
        print("R2 S3 credentials are not configured either.", file=sys.stderr)
        return 2
    client = r2_client(settings)
    missing = False
    for bucket in (settings.r2_assets_bucket, settings.r2_artifacts_bucket or settings.r2_assets_bucket):
        try:
            client.head_bucket(Bucket=bucket)
            print(f"bucket {bucket}: exists (S3 API)")
        except ClientError as exc:
            print(f"bucket {bucket}: missing ({exc.response.get('Error', {}).get('Code', 'error')})")
            missing = True
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())

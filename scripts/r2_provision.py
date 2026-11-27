"""Provision the public catalog-assets bucket on Cloudflare R2 (idempotent).

    uv run python -m scripts.r2_provision            # create/verify bucket, r2.dev, CORS
    uv run python -m scripts.r2_provision --check    # read-only: print current state

Steps:
1. Create bucket ``R2_ASSETS_BUCKET`` (default ``octopoda-catalog-assets``) if missing.
2. Enable the bucket's public ``r2.dev`` URL (development CDN; swap for a custom domain later by
   changing ``ASSETS_CDN_BASE_URL`` only).
3. Set CORS so browsers can fetch icons cross-origin (needed by the canvas PNG/SVG export).

Prints the public base URL to put in ``ASSETS_CDN_BASE_URL``.
Uses the Cloudflare API token from settings; never prints secrets.
"""

import argparse
import sys
from typing import Any

import httpx

from app.core.config import get_settings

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
    base = f"/accounts/{settings.cloudflare_account_id}/r2/buckets"
    headers = {"Authorization": f"Bearer {settings.cloudflare_api_token.get_secret_value()}"}

    with httpx.Client(base_url=API, headers=headers, timeout=30) as client:
        names = {b["name"] for b in _call(client, "GET", base).get("buckets", [])}
        if bucket not in names:
            if args.check:
                print(f"bucket {bucket}: missing")
                return 1
            _call(client, "POST", base, json={"name": bucket, "locationHint": args.location})
            print(f"bucket {bucket}: created ({args.location})")
        else:
            print(f"bucket {bucket}: exists")

        managed = _call(client, "GET", f"{base}/{bucket}/domains/managed")
        if not managed.get("enabled") and not args.check:
            managed = _call(client, "PUT", f"{base}/{bucket}/domains/managed", json={"enabled": True})
        print(f"r2.dev public access: {'enabled' if managed.get('enabled') else 'disabled'}")

        if not args.check:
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


if __name__ == "__main__":
    raise SystemExit(main())

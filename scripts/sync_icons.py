"""Upload the AWS Architecture Icons to R2 and register them in ``catalog.icons`` (idempotent).

    uv run python -m scripts.sync_icons                       # upload changed files + upsert catalog
    uv run python -m scripts.sync_icons --dry-run             # parse and report only
    uv run python -m scripts.sync_icons --source ../asset     # package root (default: ../asset)

- Only ``.svg`` files are used (PNG duplicates and .DS_Store are ignored).
- Object keys are versioned by package release (``icons/aws/2026-07-31/…``), so objects are
  uploaded with ``Cache-Control: public, max-age=31536000, immutable``.
- Unchanged objects are skipped (local MD5 == R2 ETag).
- Catalog ids are deterministic (uuid5 of the icon key): re-running never changes ids.
"""

import argparse
import asyncio
import hashlib
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.core.db.mixins import utcnow
from app.core.storage.r2 import public_url, r2_client
from app.modules.catalog.domain.icons import ParsedIcon, parse_aws_icon_path
from app.modules.catalog.infrastructure.models import IconRow, IconVariantRow

DEFAULT_SOURCE = Path(__file__).resolve().parents[2] / "asset"
CACHE_CONTROL = "public, max-age=31536000, immutable"
CONTENT_TYPE = "image/svg+xml"
BATCH = 500


@dataclass(frozen=True)
class LocalFile:
    icon: ParsedIcon
    data: bytes

    @property
    def md5(self) -> str:
        return hashlib.md5(self.data, usedforsecurity=False).hexdigest()

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


def scan(source: Path) -> list[LocalFile]:
    files = [
        LocalFile(parse_aws_icon_path(path.relative_to(source).as_posix()), path.read_bytes())
        for path in sorted(source.rglob("*.svg"))
    ]
    seen: dict[str, str] = {}
    for f in files:
        if f.icon.object_key in seen:
            raise SystemExit(
                f"duplicate object key {f.icon.object_key}: {seen[f.icon.object_key]} / {f.icon.source_path}"
            )
        seen[f.icon.object_key] = f.icon.source_path
    return files


def existing_etags(client: Any, bucket: str, prefix: str) -> dict[str, str]:
    etags: dict[str, str] = {}
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            etags[obj["Key"]] = obj["ETag"].strip('"')
    return etags


def upload(client: Any, bucket: str, files: list[LocalFile], workers: int) -> tuple[int, int]:
    prefixes = {f"icons/{f.icon.provider_id}/{f.icon.release.isoformat()}/" for f in files}
    etags: dict[str, str] = {}
    for prefix in prefixes:
        etags.update(existing_etags(client, bucket, prefix))
    todo = [f for f in files if etags.get(f.icon.object_key) != f.md5]

    def put(f: LocalFile) -> None:
        client.put_object(
            Bucket=bucket,
            Key=f.icon.object_key,
            Body=f.data,
            ContentType=CONTENT_TYPE,
            CacheControl=CACHE_CONTROL,
            Metadata={"sha256": f.sha256, "source": f.icon.source_path[:512]},
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(put, todo))
    return len(todo), len(files) - len(todo)


def catalog_rows(files: list[LocalFile]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    now = utcnow()
    by_key: dict[str, list[LocalFile]] = defaultdict(list)
    for f in files:
        by_key[f.icon.key].append(f)

    icons, variants = [], []
    for key, group in sorted(by_key.items()):
        i = group[0].icon
        icons.append(
            {
                "id": i.icon_id,
                "key": key,
                "provider_id": i.provider_id,
                "icon_set": i.icon_set,
                "slug": i.slug,
                "name": i.name,
                "service_name": i.service_name,
                "category": i.category,
                "category_name": i.category_name,
                "source_prefix": i.source_prefix,
                "storage_prefix": i.storage_prefix,
                "release": i.release,
                "updated_at": now,
            }
        )
        for f in group:
            variants.append(
                {
                    "id": f.icon.variant_id,
                    "icon_id": f.icon.icon_id,
                    "size": f.icon.size,
                    "theme": f.icon.theme,
                    "object_key": f.icon.object_key,
                    "content_type": CONTENT_TYPE,
                    "bytes": len(f.data),
                    "sha256": f.sha256,
                    "source_path": f.icon.source_path,
                    "uploaded_at": now,
                }
            )
    return icons, variants


async def upsert(database_url: str, icons: list[dict[str, Any]], variants: list[dict[str, Any]]) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            for model, rows in ((IconRow, icons), (IconVariantRow, variants)):
                table = model.__table__
                for start in range(0, len(rows), BATCH):
                    stmt = insert(table).values(rows[start : start + BATCH])
                    updatable = {c.name: stmt.excluded[c.name] for c in table.columns if c.name != "id"}
                    await conn.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=updatable))
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE, help="icon package root")
    parser.add_argument("--dry-run", action="store_true", help="parse and report; no upload, no DB")
    parser.add_argument("--skip-upload", action="store_true", help="only upsert the catalog")
    parser.add_argument("--workers", type=int, default=16)
    args = parser.parse_args()

    settings = get_settings()
    files = scan(args.source.resolve())
    icons, variants = catalog_rows(files)
    sets: dict[str, int] = defaultdict(int)
    for row in icons:
        sets[row["icon_set"].value] += 1
    total_kb = sum(len(f.data) for f in files) / 1024
    print(f"parsed {len(files)} svg files ({total_kb:.0f} KiB) → {len(icons)} icons {dict(sets)}")
    if args.dry_run:
        return 0

    if not args.skip_upload:
        uploaded, skipped = upload(r2_client(settings), settings.r2_assets_bucket, files, args.workers)
        print(f"r2 {settings.r2_assets_bucket}: uploaded {uploaded}, unchanged {skipped}")

    asyncio.run(upsert(settings.database_url, icons, variants))
    print(f"catalog: upserted {len(icons)} icons, {len(variants)} variants")
    sample = next(v for v in variants if "amazon-ec2/64" in v["object_key"])
    print(f"example: {public_url(settings, sample['object_key']) or sample['object_key']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

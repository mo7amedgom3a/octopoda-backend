"""Fetch the pinned Terraform provider schema and write trimmed per-kind attribute files.

    uv run python -m scripts.catalog_schema              # terraform init + providers schema -json
    uv run python -m scripts.catalog_schema --reuse      # re-trim from the cached raw schema
    uv run python -m scripts.catalog_schema --check      # fail if the committed files are stale

Requires network on the first run (downloads the pinned provider, ~700 MB, cached in
``~/.terraform.d/plugin-cache``). Nothing here touches the database or the application.

The output is **layer A**: the complete Terraform attribute surface per kind (inputs, required
flags, computed-only flags, sensitive, deprecated, nested blocks). It is committed so that
``make catalog-generate`` and ``make seed-catalog`` stay offline and deterministic.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

BACKEND = Path(__file__).resolve().parents[1]
DEFAULT_KINDS_FILE = BACKEND / "catalog" / "aws" / "kinds.yaml"
DEFAULT_OUT = BACKEND / "catalog" / "aws"
DEFAULT_CACHE = BACKEND / ".cache" / "catalog"

DESCRIPTION_LIMIT = 240
SCHEMA_NAMESPACE = "registry.terraform.io"


@dataclass(frozen=True, slots=True)
class KindSpec:
    type_key: str
    role: str


@dataclass(frozen=True, slots=True)
class KindsFile:
    provider: str
    terraform_source: str
    version: str
    kinds: tuple[KindSpec, ...]


def load_kinds_file(path: Path) -> KindsFile:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    try:
        kinds = tuple(KindSpec(str(k["typeKey"]), str(k.get("role", "primary"))) for k in raw["kinds"])
    except (KeyError, TypeError) as exc:
        raise SystemExit(f"{path}: malformed kinds file: {exc}") from exc
    if not kinds:
        raise SystemExit(f"{path}: no kinds listed")
    seen: set[str] = set()
    for kind in kinds:
        if kind.type_key in seen:
            raise SystemExit(f"{path}: duplicate kind {kind.type_key}")
        seen.add(kind.type_key)
    return KindsFile(
        provider=str(raw["provider"]),
        terraform_source=str(raw["terraformSource"]),
        version=str(raw["version"]),
        kinds=kinds,
    )


def _clean(text: str | None) -> str | None:
    if not text:
        return None
    collapsed = " ".join(text.split())
    if len(collapsed) <= DESCRIPTION_LIMIT:
        return collapsed
    cut = collapsed[: DESCRIPTION_LIMIT - 1].rsplit(" ", 1)[0]
    return f"{cut}…"


def _attr(spec: dict[str, Any]) -> dict[str, Any]:
    return {
        "tfType": spec["type"],
        "required": bool(spec.get("required")),
        "optional": bool(spec.get("optional")),
        "computed": bool(spec.get("computed")),
        "sensitive": bool(spec.get("sensitive")),
        "deprecated": bool(spec.get("deprecated")),
        "description": _clean(spec.get("description")),
    }


def _block(entry: dict[str, Any]) -> dict[str, Any]:
    """A `block_types` entry wraps the real block under `"block"`; attributes live there."""
    block = entry.get("block") or {}
    return {
        "nesting": str(entry["nesting_mode"]),
        "minItems": int(entry.get("min_items") or 0),
        "maxItems": int(entry["max_items"]) if entry.get("max_items") is not None else None,
        "attributes": {name: _attr(spec) for name, spec in (block.get("attributes") or {}).items()},
        "blocks": {name: _block(sub) for name, sub in (block.get("block_types") or {}).items()},
    }


def trim_resource(resource: dict[str, Any]) -> dict[str, Any]:
    block = resource["block"]
    return {
        "providerSchemaVersion": int(resource.get("version") or 0),
        "description": _clean(resource.get("description")),
        "attributes": {name: _attr(spec) for name, spec in (block.get("attributes") or {}).items()},
        "blocks": {name: _block(sub) for name, sub in (block.get("block_types") or {}).items()},
    }


def kind_document(spec: KindSpec, kinds_file: KindsFile, resource: dict[str, Any]) -> dict[str, Any]:
    trimmed = trim_resource(resource)
    return {
        "typeKey": spec.type_key,
        "provider": kinds_file.provider,
        "role": spec.role,
        "terraformSource": kinds_file.terraform_source,
        "sourceVersion": kinds_file.version,
        **trimmed,
    }


def _canonical_bytes(document: dict[str, Any]) -> bytes:
    return (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _terraform_binary() -> str:
    binary = shutil.which("terraform")
    if binary is None:
        raise SystemExit(
            "terraform is not on PATH. Install Terraform >= 1.9 or run with --reuse/--check "
            "against a cached schema (.cache/catalog)."
        )
    return binary


def fetch_raw_schema(kinds_file: KindsFile, cache_dir: Path, *, reuse: bool) -> tuple[dict[str, Any], Path]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    raw_path = cache_dir / f"{kinds_file.provider}-{kinds_file.version}.schema.json"
    if reuse and raw_path.exists():
        print(f"reusing cached schema {raw_path}")
        return json.loads(raw_path.read_text(encoding="utf-8")), raw_path

    (cache_dir / "main.tf").write_text(_main_tf(kinds_file), encoding="utf-8")
    binary = _terraform_binary()
    env = {
        **os.environ,
        "TF_IN_AUTOMATION": "1",
        "CHECKPOINT_DISABLE": "1",
        "TF_PLUGIN_CACHE_DIR": os.environ.get(
            "TF_PLUGIN_CACHE_DIR", str(Path.home() / ".terraform.d" / "plugin-cache")
        ),
    }
    print(f"terraform init ({kinds_file.terraform_source} {kinds_file.version}) …")
    subprocess.run(  # noqa: S603 - fixed binary, fixed args
        [binary, "init", "-input=false", "-no-color"],
        cwd=cache_dir,
        env=env,
        check=True,
        stdout=subprocess.DEVNULL,
    )
    print("terraform providers schema -json …")
    with raw_path.open("wb") as fh:
        subprocess.run(  # noqa: S603 - fixed binary, fixed args
            [binary, "providers", "schema", "-json"],
            cwd=cache_dir,
            env=env,
            check=True,
            stdout=fh,
        )
    print(f"raw schema: {raw_path} ({raw_path.stat().st_size / 1e6:.1f} MB)")
    return json.loads(raw_path.read_text(encoding="utf-8")), raw_path


def _main_tf(kinds_file: KindsFile) -> str:
    return (
        "# Scratch root used only by `make catalog-fetch` to obtain the provider schema.\n"
        "# Never applied; no resources, no backend, no cloud credentials.\n"
        "terraform {\n"
        '  required_version = ">= 1.9"\n'
        "  required_providers {\n"
        f"    {kinds_file.provider} = {{\n"
        f'      source  = "{kinds_file.terraform_source}"\n'
        f'      version = "= {kinds_file.version}"\n'
        "    }\n"
        "  }\n"
        "}\n"
    )


def provider_resources(raw: dict[str, Any], kinds_file: KindsFile) -> dict[str, Any]:
    key = f"{SCHEMA_NAMESPACE}/{kinds_file.terraform_source}"
    providers = raw.get("provider_schemas") or {}
    if key not in providers:
        raise SystemExit(f"provider schema does not contain {key}; got {sorted(providers)}")
    resources = providers[key].get("resource_schemas") or {}
    missing = [k.type_key for k in kinds_file.kinds if k.type_key not in resources]
    if missing:
        raise SystemExit(f"provider schema is missing kinds: {', '.join(sorted(missing))}")
    return resources


def build_documents(
    raw: dict[str, Any], kinds_file: KindsFile, raw_sha: str
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    resources = provider_resources(raw, kinds_file)
    documents: dict[str, dict[str, Any]] = {}
    for spec in kinds_file.kinds:
        document = kind_document(spec, kinds_file, resources[spec.type_key])
        document["sourceSha256"] = raw_sha
        documents[spec.type_key] = document
    manifest = {
        "provider": kinds_file.provider,
        "terraformSource": kinds_file.terraform_source,
        "sourceVersion": kinds_file.version,
        "generatedBy": "scripts.catalog_schema",
        "rawSchemaSha256": raw_sha,
        "kinds": {
            key: {
                "role": doc["role"],
                "providerSchemaVersion": doc["providerSchemaVersion"],
                "file": f"{key}.attributes.json",
                "sha256": _sha256(_canonical_bytes(doc)),
            }
            for key, doc in sorted(documents.items())
        },
    }
    return documents, manifest


def write_documents(
    out_dir: Path, documents: dict[str, dict[str, Any]], manifest: dict[str, Any]
) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    changed: list[str] = []
    for key, document in sorted(documents.items()):
        path = out_dir / f"{key}.attributes.json"
        data = _canonical_bytes(document)
        if not path.exists() or path.read_bytes() != data:
            path.write_bytes(data)
            changed.append(path.name)
    manifest_path = out_dir / "manifest.json"
    manifest_data = _canonical_bytes(manifest)
    if not manifest_path.exists() or manifest_path.read_bytes() != manifest_data:
        manifest_path.write_bytes(manifest_data)
        changed.append(manifest_path.name)
    return changed


def check_documents(
    out_dir: Path, documents: dict[str, dict[str, Any]], manifest: dict[str, Any]
) -> list[str]:
    stale: list[str] = []
    for key, document in sorted(documents.items()):
        path = out_dir / f"{key}.attributes.json"
        if not path.exists() or path.read_bytes() != _canonical_bytes(document):
            stale.append(path.name)
    manifest_path = out_dir / "manifest.json"
    if not manifest_path.exists() or manifest_path.read_bytes() != _canonical_bytes(manifest):
        stale.append(manifest_path.name)
    return stale


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--kinds", type=Path, default=DEFAULT_KINDS_FILE, help="kinds file")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="catalog/<provider>/ root")
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE, help="terraform scratch root")
    parser.add_argument("--reuse", action="store_true", help="reuse the cached raw schema")
    parser.add_argument(
        "--check", action="store_true", help="verify committed files match the raw schema; no writes"
    )
    args = parser.parse_args()

    kinds_file = load_kinds_file(args.kinds.resolve())
    out_dir = args.out.resolve() / kinds_file.version

    if args.check:
        raw_path = args.cache_dir.resolve() / f"{kinds_file.provider}-{kinds_file.version}.schema.json"
        if not raw_path.exists():
            raise SystemExit(f"no cached schema at {raw_path}; run `make catalog-fetch` before `--check`")
        raw = json.loads(raw_path.read_text(encoding="utf-8"))
        raw_sha = _sha256(raw_path.read_bytes())
        documents, manifest = build_documents(raw, kinds_file, raw_sha)
        stale = check_documents(out_dir, documents, manifest)
        if stale:
            print("stale generated catalog files:")
            for name in stale:
                print(f"  - {out_dir / name}")
            return 1
        print(f"generated catalog is up to date ({len(documents)} kinds in {out_dir})")
        return 0

    raw, raw_path = fetch_raw_schema(kinds_file, args.cache_dir.resolve(), reuse=args.reuse)
    raw_sha = _sha256(raw_path.read_bytes())
    documents, manifest = build_documents(raw, kinds_file, raw_sha)
    changed = write_documents(out_dir, documents, manifest)
    total = sum((out_dir / f"{k}.attributes.json").stat().st_size for k in documents)
    print(f"{len(documents)} kinds → {out_dir} ({total / 1e6:.2f} MB)")
    if changed:
        print("written: " + ", ".join(changed))
    else:
        print("no changes (already up to date)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

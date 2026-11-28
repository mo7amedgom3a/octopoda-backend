"""Enrich the generated catalog with defaults/enums from the pinned provider docs, then validate.

    uv run python -m scripts.catalog_generate             # fetch docs (cached) + validate
    uv run python -m scripts.catalog_generate --reuse     # offline: cache only
    uv run python -m scripts.catalog_generate --check     # fail if committed docs.json is stale

Why this exists: `terraform providers schema -json` has types and required/optional/computed but
**no defaults and no enums**. The provider docs (pinned to the provider tag) do carry them, in a
machine-friendly shape:

    * `memory_size` - (Optional) Amount of memory in MB…. Defaults to `128`.
    * `runtime` - (Optional) … See [Runtimes] for valid values.

So we parse the "Argument Reference" section and commit `<kind>.docs.json` next to the attribute
surface. Curated YAML defaults always win over parsed ones (the seeder merges them).

This script never touches the database. The JSON Schema itself is built at seed time from the
attribute snapshot, so it is committed only once (no duplicate artifacts).
"""

import argparse
import json
import re
import urllib.request
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from app.modules.catalog.application.json_schema_builder import (
    build_config_schema,
    flatten_attributes,
    top_level_required,
)
from scripts.catalog_schema import DEFAULT_CACHE, DEFAULT_OUT, load_kinds_file

BACKEND = Path(__file__).resolve().parents[1]
DEFAULT_KINDS_FILE = BACKEND / "catalog" / "aws" / "kinds.yaml"
DOCS_URL = "https://raw.githubusercontent.com/hashicorp/terraform-provider-aws/v{version}/website/docs/r/{name}.html.markdown"

_ENTRY = re.compile(r"^\* `(?P<name>[a-z0-9_]+)` - \((?P<flag>Required|Optional)\) (?P<text>.*)$")
_DEFAULT = re.compile(r"(?:Defaults? to|Default:|Default is)\s+`(?P<value>[^`]+)`")
_ENUM = re.compile(r"Valid values (?:are|:)\s+(?P<values>.+?)(?:\.\s|\.$|$)")
_TICKED = re.compile(r"`([^`]+)`")
_MIN_ENUM_VALUES = 2
_PLAIN_VALUE = re.compile(r"^[A-Za-z0-9_.:/+-]+$")
_ARGUMENT_HEADING = re.compile(r"^##+\s+Argument Reference\s*$", re.IGNORECASE)
_NEXT_HEADING = re.compile(r"^##+\s+(?!Argument Reference)(?P<title>.+)$")


def parse_literal(raw: str) -> Any:
    """Parse a documented default: JSON first (lists/numbers/bools), else the bare string."""
    text = raw.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def parse_docs(markdown: str) -> dict[str, dict[str, Any]]:
    """Extract top-level defaults and enums from one provider docs page."""
    lines = markdown.splitlines()
    start = next((i for i, line in enumerate(lines) if _ARGUMENT_HEADING.match(line)), None)
    if start is None:
        return {"defaults": {}, "enums": {}}
    end = next((i for i in range(start + 1, len(lines)) if _NEXT_HEADING.match(lines[i])), len(lines))
    defaults: dict[str, Any] = {}
    enums: dict[str, list[str]] = {}
    current: tuple[str, list[str]] | None = None

    def flush() -> None:
        nonlocal current
        if current is None:
            return
        name, parts = current
        text = " ".join(parts)
        if match := _DEFAULT.search(text):
            defaults[name] = parse_literal(match.group("value"))
        if match := _ENUM.search(text):
            # Only scalar-looking values: `["x86_64"]` style literals are array/documentation
            # artifacts, not something an `enum` keyword can express.
            values = [v for v in _TICKED.findall(match.group("values")) if _PLAIN_VALUE.match(v)]
            if len(values) >= _MIN_ENUM_VALUES:
                enums[name] = values
        current = None

    for line in lines[start + 1 : end]:
        if match := _ENTRY.match(line):
            flush()
            current = (match.group("name"), [match.group("text")])
        elif current is not None and line.startswith((" ", "\t")):
            current[1].append(line.strip())
        elif current is not None and not line.strip():
            flush()
    flush()
    return {"defaults": defaults, "enums": enums}


def fetch_docs(version: str, type_key: str, cache_dir: Path, *, reuse: bool) -> str:
    """Provider docs are named after the Terraform resource without the `aws_` prefix."""
    name = type_key.removeprefix("aws_")
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{type_key}.markdown"
    if path.exists() and reuse:
        return path.read_text(encoding="utf-8")
    url = DOCS_URL.format(version=version, name=name)
    try:
        with urllib.request.urlopen(url, timeout=30) as response:  # noqa: S310 - fixed host
            text = response.read().decode("utf-8")
    except Exception as exc:  # docs are an enrichment, never a hard requirement
        if path.exists():
            print(f"  ! {type_key}: docs fetch failed ({exc}); using cache")
            return path.read_text(encoding="utf-8")
        raise SystemExit(f"{type_key}: docs fetch failed and no cache: {url} ({exc})") from exc
    path.write_text(text, encoding="utf-8")
    return text


def docs_document(kind: dict[str, Any], markdown: str) -> dict[str, Any]:
    parsed = parse_docs(markdown)
    attribute_names = set(kind.get("attributes") or {})
    for block_name, block in (kind.get("blocks") or {}).items():
        for attr_name in block.get("attributes") or {}:
            attribute_names.add(f"{block_name}.{attr_name}")
    # Only keep entries the schema can actually use (top-level inputs, no computed-only).
    inputs = {}
    for name, attr in (kind.get("attributes") or {}).items():
        if attr.get("optional") or attr.get("required"):
            inputs[name] = attr
    defaults = {k: v for k, v in parsed["defaults"].items() if k in inputs}
    enums = {k: v for k, v in parsed["enums"].items() if k in inputs}
    return {
        "typeKey": kind["typeKey"],
        "sourceVersion": kind.get("sourceVersion", ""),
        "defaults": defaults,
        "enums": enums,
        "ignoredDefaults": sorted(set(parsed["defaults"]) - set(defaults)),
        "ignoredEnums": sorted(set(parsed["enums"]) - set(enums)),
        "unknownDocNames": sorted((set(defaults) | set(enums)) - attribute_names),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--kinds", type=Path, default=DEFAULT_KINDS_FILE)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--reuse", action="store_true", help="do not fetch docs; use the cache")
    parser.add_argument("--check", action="store_true", help="verify committed docs.json is current")
    args = parser.parse_args()

    kinds_file = load_kinds_file(args.kinds.resolve())
    out_dir = args.out.resolve() / kinds_file.version
    cache_dir = args.cache_dir.resolve() / "docs" / kinds_file.version
    docs_dir = out_dir / "docs"
    stale: list[str] = []
    total_defaults = total_enums = total_required = 0

    for spec in kinds_file.kinds:
        attributes_path = out_dir / f"{spec.type_key}.attributes.json"
        if not attributes_path.exists():
            raise SystemExit(f"missing {attributes_path}; run `make catalog-fetch` first")
        kind = json.loads(attributes_path.read_text(encoding="utf-8"))
        markdown = fetch_docs(kinds_file.version, spec.type_key, cache_dir, reuse=args.reuse)
        document = docs_document(kind, markdown)
        payload = (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8")

        schema = build_config_schema(kind)
        Draft202012Validator.check_schema(schema)
        required = top_level_required(schema)
        flat = flatten_attributes(kind)
        total_defaults += len(document["defaults"])
        total_enums += len(document["enums"])
        total_required += len(required)

        if args.check:
            path = docs_dir / f"{spec.type_key}.docs.json"
            if not path.exists() or path.read_bytes() != payload:
                stale.append(path.name)
            continue
        docs_dir.mkdir(parents=True, exist_ok=True)
        path = docs_dir / f"{spec.type_key}.docs.json"
        if not path.exists() or path.read_bytes() != payload:
            path.write_bytes(payload)
        print(
            f"{spec.type_key:28s} attrs={len(flat):3d} required={len(required):2d} "
            f"defaults={len(document['defaults']):3d} enums={len(document['enums']):2d}"
        )

    if args.check:
        if stale:
            print("stale docs snapshots:")
            for name in stale:
                print(f"  - {docs_dir / name}")
            return 1
        print(f"docs snapshots up to date ({len(kinds_file.kinds)} kinds)")
        return 0

    print(
        f"{len(kinds_file.kinds)} kinds: {total_required} required paths, "
        f"{total_defaults} defaults, {total_enums} enums"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

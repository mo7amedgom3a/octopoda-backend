"""The built-in RAG corpus and the source loaders of the ingestion workflow (A-RAG-01).

Sources, all public or ours:

- ``*.md`` next to this module: curated AWS / Well-Architected guidance for the MVP kinds, each
  with front matter (title, url, corpus, service) so a passage cites its AWS page;
- Octopoda's own docs (the ``.octo`` DSL reference);
- the catalog: one generated document per kind (parents, defaults, required attributes,
  connections), built from ``list_kinds`` / ``get_kind`` at ingest time.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from app.modules.agents.application.knowledge import KnowledgeSource

_DIR = Path(__file__).parent
_DSL_README = _DIR.parents[2] / "dsl" / "README.md"


def _front_matter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---\n"):
        return {}, text
    header, _, body = text[4:].partition("\n---\n")
    meta = {}
    for line in header.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            meta[key.strip()] = value.strip()
    return meta, body


def builtin_sources() -> list[KnowledgeSource]:
    sources: list[KnowledgeSource] = []
    for path in sorted(_DIR.glob("*.md")):
        meta, body = _front_matter(path.read_text(encoding="utf-8"))
        sources.append(
            KnowledgeSource(
                corpus=meta.get("corpus", "aws"),
                uri=meta.get("url", f"octopoda://knowledge/{path.stem}"),
                title=meta.get("title", path.stem),
                text=body,
                service=meta.get("service"),
            )
        )
    if _DSL_README.exists():
        sources.append(
            KnowledgeSource(
                corpus="octopoda",
                uri="octopoda://docs/dsl",
                title="The .octo DSL",
                text=_DSL_README.read_text(encoding="utf-8"),
            )
        )
    return sources


def catalog_sources(kinds: Iterable[dict[str, Any]]) -> list[KnowledgeSource]:
    """One document per catalog kind (``get_kind`` shape)."""
    sources: list[KnowledgeSource] = []
    for kind in kinds:
        key = str(kind.get("typeKey") or "")
        if not key:
            continue
        lines = [
            f"Octopoda catalog kind `{key}` ({kind.get('displayName') or key}).",
            f"Allowed parents: {', '.join(kind.get('allowedParents') or []) or 'none (a root kind)'}.",
            f"Required attributes: {', '.join(kind.get('requiredAttrs') or []) or 'none'}.",
            f"Companions: {', '.join(kind.get('companions') or []) or 'none'}.",
        ]
        defaults = kind.get("defaults") or {}
        if defaults:
            lines.append(
                "Defaults: " + ", ".join(f"{name}={value}" for name, value in sorted(defaults.items())) + "."
            )
        for rule in kind.get("connections") or []:
            intents = ", ".join(rule.get("intents") or [])
            lines.append(f"Connection {rule.get('direction')} {rule.get('kind')}: intents {intents}.")
        sources.append(
            KnowledgeSource(
                corpus="catalog",
                uri=f"octopoda://catalog/{key}",
                title=f"Catalog kind {key}",
                text="\n".join(lines),
                service=key.removeprefix("aws_").split("_")[0] if key.startswith("aws_") else None,
            )
        )
    return sources


__all__ = ["builtin_sources", "catalog_sources"]

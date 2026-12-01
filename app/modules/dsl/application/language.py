"""The ``.octo`` language description the editor registers (A-DSL-08).

One JSON document: keywords, kinds (tokens, parents, companions, attribute keys with type, enum
and default), intents with their aliases, and a Monaco *Monarch* tokenizer. Built from the live
catalog, so completions never drift from what the warehouse accepts.
"""

from __future__ import annotations

from typing import Any

from app.modules.dsl.domain.kinds import (
    EXTRA_KIND_ALIASES,
    INTENT_ALIASES,
    KEYWORD_ARCHITECTURE,
    KEYWORD_OF,
    KEYWORD_WAS,
    KindIndex,
)
from app.shared.vocabulary import Intent

LANGUAGE_ID = "octo"
LANGUAGE_VERSION = "0.1"
_DESCRIPTION_LIMIT = 200


def _attribute(key: str, schema: dict[str, Any], default: Any, has_default: bool) -> dict[str, Any]:
    out: dict[str, Any] = {"key": key, "type": schema.get("type", "any")}
    if "enum" in schema:
        out["enum"] = list(schema["enum"])
    if has_default:
        out["default"] = default
    description = schema.get("description")
    if isinstance(description, str) and description:
        out["description"] = description[:_DESCRIPTION_LIMIT]
    if schema.get("x-tf-block"):
        out["block"] = schema["x-tf-block"]
    return out


def language_spec(index: KindIndex) -> dict[str, Any]:
    extra_by_key: dict[str, list[str]] = {}
    for alias, key in EXTRA_KIND_ALIASES.items():
        if key in index:
            extra_by_key.setdefault(key, []).append(alias)
    kinds = []
    for kind in index.all():
        kinds.append(
            {
                "token": kind.alias,
                "typeKey": kind.type_key,
                "aliases": sorted(extra_by_key.get(kind.type_key, [])),
                "displayName": kind.display_name,
                "container": kind.is_container,
                "parents": sorted(index.alias_for(p) for p in kind.allowed_parents),
                "companions": sorted(index.alias_for(c) for c in kind.companions),
                "freeForm": not kind.closed,
                "attributes": [
                    _attribute(
                        key,
                        dict(kind.properties[key]),
                        kind.defaults.get(key),
                        key in kind.defaults,
                    )
                    for key in sorted(kind.properties)
                ],
                "connections": [
                    {
                        "target": index.alias_for(rule.target),
                        "intents": sorted(rule.intents),
                        "actions": sorted(rule.actions),
                    }
                    for rule in sorted(kind.outbound, key=lambda r: r.target)
                ],
            }
        )
    aliases_by_intent: dict[str, list[str]] = {}
    for alias, intent in INTENT_ALIASES.items():
        aliases_by_intent.setdefault(intent.value, []).append(alias)
    intents = [
        {"value": intent.value, "aliases": sorted(aliases_by_intent.get(intent.value, []))}
        for intent in Intent
    ]
    keywords = [KEYWORD_ARCHITECTURE, KEYWORD_OF, KEYWORD_WAS]
    return {
        "id": LANGUAGE_ID,
        "version": LANGUAGE_VERSION,
        "extensions": [".octo"],
        "lineComment": "#",
        "keywords": keywords,
        "kinds": kinds,
        "intents": intents,
        "monarch": _monarch(index, keywords, intents),
    }


def _monarch(index: KindIndex, keywords: list[str], intents: list[dict[str, Any]]) -> dict[str, Any]:
    """A Monarch tokenizer (``monaco.languages.setMonarchTokensProvider``)."""
    intent_words = sorted({i["value"] for i in intents} | {a for i in intents for a in i["aliases"]})
    return {
        "defaultToken": "",
        "keywords": keywords,
        "kinds": index.tokens(),
        "intents": intent_words,
        "tokenizer": {
            "root": [
                [r"#.*$", "comment"],
                [r"->", "operator"],
                [r'"([^"\\]|\\.)*"', "string"],
                [r"\[", {"token": "delimiter.bracket", "next": "@actions"}],
                [r"[A-Za-z0-9_.-]+(?==)", "attribute.name"],
                [r"=", {"token": "delimiter", "next": "@value"}],
                [
                    r"[a-z0-9][a-z0-9_-]*",
                    {
                        "cases": {
                            "@keywords": "keyword",
                            "@kinds": "type",
                            "@intents": "keyword.operator",
                            "@default": "identifier",
                        }
                    },
                ],
                [r":", "delimiter"],
                [r"\s+", "white"],
            ],
            "value": [
                [r'"([^"\\]|\\.)*"', {"token": "string", "next": "@pop"}],
                [r"-?\d+(\.\d+)?([eE][-+]?\d+)?(?=\s|$)", {"token": "number", "next": "@pop"}],
                [r"(true|false|null)(?=\s|$)", {"token": "keyword.constant", "next": "@pop"}],
                [r"[\[{][^\s]*", {"token": "string.json", "next": "@pop"}],
                [r"[^\s]+", {"token": "string.unquoted", "next": "@pop"}],
            ],
            "actions": [
                [r"\]", {"token": "delimiter.bracket", "next": "@pop"}],
                [r",", "delimiter"],
                [r"[^\s,\]]+", "string.action"],
                [r"\s+", "white"],
            ],
        },
    }


__all__ = ["LANGUAGE_ID", "LANGUAGE_VERSION", "language_spec"]

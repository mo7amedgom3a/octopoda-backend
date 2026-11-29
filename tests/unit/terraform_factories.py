"""Factories for terraform unit tests: real catalog rules, synthetic plan documents."""

import json
from pathlib import Path
from typing import Any

from app.modules.catalog.application.catalog_set import (
    AssembledKind,
    CatalogSet,
    assemble_all,
    load_catalog_set,
)
from app.modules.terraform.ports.outbound import EdgeRuleDTO, KindRule, ParentRuleDTO
from scripts.catalog_schema import load_kinds_file

BACKEND = Path(__file__).resolve().parents[2]
KINDS_FILE = BACKEND / "catalog" / "aws" / "kinds.yaml"
DEFINITIONS_DIR = BACKEND / "app" / "modules" / "catalog" / "definitions"
FIXTURE_PLAN = BACKEND / "examples" / "orders-infra" / "plan.json"


def catalog() -> CatalogSet:
    kinds = load_kinds_file(KINDS_FILE)
    return load_catalog_set(
        definitions_dir=DEFINITIONS_DIR,
        provider=kinds.provider,
        generated_dir=BACKEND / "catalog" / kinds.provider / kinds.version,
        roles={spec.type_key: spec.role for spec in kinds.kinds},
        source_version=kinds.version,
    )


def assembled() -> dict[str, AssembledKind]:
    return assemble_all(catalog())


def rules() -> dict[str, KindRule]:
    """The seeded catalog as the importer sees it through ``CatalogKinds``."""
    return {name: rule(kind) for name, kind in assembled().items()}


def rule(kind: AssembledKind) -> KindRule:
    definition = kind.definition
    return KindRule(
        type_key=definition.metadata.name,
        canonical_kind=definition.metadata.canonical_kind,
        parents=tuple(
            ParentRuleDTO(kind=parent.kind, via=parent.via, required=parent.required)
            for parent in definition.placement.allowed_parents
        ),
        companions=tuple(companion.kind for companion in definition.companions),
        connections=tuple(
            EdgeRuleDTO(
                kind=side.to or side.from_ or "",
                intents=tuple(intent.value for intent in side.intents),
                actions=tuple(sorted({action for actions in side.iam.values() for action in actions})),
                compiles=tuple(side.compiles),
            )
            for side in definition.connections.outbound
        ),
        defaults=kind.defaults,
        required_attrs=tuple(kind.required_attrs),
        schema=kind.schema,
    )


def tiny_rule(
    type_key: str,
    *,
    parents: tuple[tuple[str, str], ...] = (),
    companions: tuple[str, ...] = (),
    connections: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (),
    schema: dict[str, Any] | None = None,
) -> KindRule:
    return KindRule(
        type_key=type_key,
        canonical_kind=type_key,
        parents=tuple(ParentRuleDTO(kind=kind, via=via) for kind, via in parents),
        companions=companions,
        connections=tuple(
            EdgeRuleDTO(kind=other, intents=intents, actions=actions)
            for other, intents, actions in connections
        ),
        schema=schema
        or {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "vpc_id": {"type": "string"},
                "subnet_ids": {"type": "array", "items": {"type": "string"}},
                "tags": {"type": "object", "additionalProperties": {"type": "string"}},
                "count": {"type": "number"},
                "computed_only": {"type": "string"},
            },
            "additionalProperties": False,
        },
    )


def resource(
    address: str,
    type_key: str,
    *,
    after: dict[str, Any] | None = None,
    unknown: dict[str, Any] | None = None,
    references: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    body = {
        "address": address,
        "mode": "managed",
        "type": type_key,
        "name": address.rsplit(".", 1)[-1],
        "change": {
            "actions": ["create"],
            "after": after or {},
            "after_unknown": unknown or {},
            "after_sensitive": {},
        },
    }
    return body


def plan(
    resources: list[dict[str, Any]],
    expressions: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    configuration = {
        "root_module": {
            "resources": [
                {
                    "address": item["address"],
                    "mode": "managed",
                    "type": item["type"],
                    "name": item["name"],
                    "expressions": (expressions or {}).get(item["address"], {}),
                }
                for item in resources
            ]
        }
    }
    return {"format_version": "1.2", "resource_changes": resources, "configuration": configuration}


def expression(references: list[str] | None = None, value: Any = None) -> dict[str, Any]:
    if references is not None:
        return {"references": references}
    return {"constant_value": value}


def fixture_plan() -> dict[str, Any]:
    return json.loads(FIXTURE_PLAN.read_text(encoding="utf-8"))

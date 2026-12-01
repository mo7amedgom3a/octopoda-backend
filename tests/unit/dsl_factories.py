"""Offline DSL fixtures: the real catalog definitions as ``DslKind``s (no database)."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

from app.modules.catalog.application.catalog_set import assemble_all, load_catalog_set
from app.modules.dsl.domain.graph import GraphComponent, GraphEdge, GraphModel
from app.modules.dsl.domain.kinds import ConnectionRule, DslKind, KindIndex
from app.modules.dsl.domain.printer import print_graph
from app.modules.terraform.application.importer import build_import
from app.modules.terraform.application.sanitizer import sanitize_plan
from scripts.catalog_schema import load_kinds_file
from tests.unit import terraform_factories

BACKEND = Path(__file__).resolve().parents[2]
DEFINITIONS_DIR = BACKEND / "app" / "modules" / "catalog" / "definitions"
KINDS_FILE = BACKEND / "catalog" / "aws" / "kinds.yaml"


@cache
def catalog_kinds() -> tuple[DslKind, ...]:
    kinds_file = load_kinds_file(KINDS_FILE)
    catalog = load_catalog_set(
        definitions_dir=DEFINITIONS_DIR,
        provider=kinds_file.provider,
        generated_dir=BACKEND / "catalog" / kinds_file.provider / kinds_file.version,
        roles={spec.type_key: spec.role for spec in kinds_file.kinds},
        source_version=kinds_file.version,
    )
    out: list[DslKind] = []
    for name, assembled in assemble_all(catalog).items():
        definition = assembled.definition
        properties: dict[str, Any] = dict(assembled.schema.get("properties") or {})
        outbound = tuple(
            ConnectionRule(
                target=side.to or "",
                intents=frozenset(str(i) for i in side.intents),
                actions=frozenset(a for actions in side.iam.values() for a in actions),
            )
            for side in definition.connections.outbound
            if side.to
        )
        out.append(
            DslKind(
                type_key=name,
                properties=properties,
                closed=assembled.schema.get("additionalProperties") is False,
                defaults=assembled.defaults,
                allowed_parents=frozenset(p.kind for p in definition.placement.allowed_parents),
                outbound=outbound,
                companions=frozenset(c.kind for c in definition.companions),
                enums={k: tuple(v["enum"]) for k, v in properties.items() if "enum" in v},
                is_container=definition.placement.container,
                display_name=definition.metadata.display_name,
            )
        )
    return tuple(out)


def kind_index() -> KindIndex:
    return KindIndex(catalog_kinds())


def component(
    cid: str,
    handle: str,
    kind: str,
    *,
    parent: str | None = None,
    owner: str | None = None,
    **overrides: Any,
) -> GraphComponent:
    return GraphComponent(cid, handle, kind, parent, owner, dict(overrides))


def edge(eid: str, src: str, dst: str, intent: str, **kw: Any) -> GraphEdge:
    return GraphEdge(eid, src, dst, intent, **kw)


def graph(*items: GraphComponent | GraphEdge, revision: int = 1) -> GraphModel:
    return GraphModel(
        [i for i in items if isinstance(i, GraphComponent)],
        [i for i in items if isinstance(i, GraphEdge)],
        revision=revision,
    )


def graph_from_ops(ops: list[dict[str, Any]], revision: int = 1) -> GraphModel:
    """Apply ``component.add``/``edge.add`` ops to an empty graph (temp ids become ids)."""
    components: list[GraphComponent] = []
    edges: list[GraphEdge] = []
    for position, op in enumerate(ops):
        if op["op"] == "component.add":
            draft = op["component"]
            components.append(
                GraphComponent(
                    id=draft.get("tempId") or draft["handle"],
                    handle=draft["handle"],
                    kind=draft["kind"],
                    parent_id=draft.get("parentId"),
                    owned_by_id=draft.get("ownedById"),
                    overrides=dict(draft.get("overrides") or {}),
                )
            )
        elif op["op"] == "edge.add":
            draft = op["edge"]
            edges.append(
                GraphEdge(
                    id=draft.get("tempId") or f"e{position}",
                    from_id=draft["fromId"],
                    to_id=draft["toId"],
                    intent=draft["intent"],
                    protocol=draft.get("protocol"),
                    port=draft.get("port"),
                    actions=tuple(draft.get("actions") or ()),
                    config=dict(draft.get("config") or {}),
                )
            )
    return GraphModel(components, edges, revision=revision)


@cache
def orders_infra_ops() -> tuple[dict[str, Any], ...]:
    """The ``examples/orders-infra`` import, mapped offline exactly as the import job does."""
    sanitized = sanitize_plan(terraform_factories.fixture_plan())
    result = build_import(sanitized.document, terraform_factories.rules(), redacted=sanitized.redacted)
    return tuple(result.ops)


def orders_infra_graph() -> GraphModel:
    return graph_from_ops(list(orders_infra_ops()))


if __name__ == "__main__":  # regenerate the golden file (see examples/orders-infra/README.md)
    print(print_graph(orders_infra_graph(), architecture_name="orders-infra"), end="")

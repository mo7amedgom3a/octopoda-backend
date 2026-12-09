"""A cost scenario's lever values, as sent by a client, checked and resolved against the graph.

The API sends ``{services: {<cmp id or handle>: {<lever>: value}}, global: {<lever>: value}}``.
``resolve_changes`` validates every lever against ``levers.LEVERS`` (unknown component, unknown
lever or out-of-range value → 422 naming the path), keys services by component id, and splits the
changes the way "Apply" treats them:

* config levers → ``component.update`` ops on ``/overrides/<top-level attribute>`` (a nested lever
  such as ``root_block_device.0.volume_size`` rewrites the whole attribute), for a proposal;
* usage levers → per-component usage assumptions; global levers → estimate-wide assumptions.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.modules.cost.application.errors import CostInputError
from app.modules.cost.application.levers import (
    LeverSource,
    coerce,
    find_global,
    find_lever,
    get_path,
    set_path,
    stored,
)
from app.modules.cost.domain.inputs import CostInput
from app.modules.cost.ports.outbound import ArchitectureGraphDTO, ProposalRefDTO

MAX_CHANGES = 200


@dataclass(frozen=True, slots=True)
class ScenarioChanges:
    services: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    global_: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AppliedScenario:
    assumptions_saved: bool
    proposal: ProposalRefDTO | None


@dataclass
class ResolvedChanges:
    service_levers: dict[str, dict[str, Any]] = field(default_factory=dict)
    global_levers: dict[str, Any] = field(default_factory=dict)
    usage_by_service: dict[str, dict[str, Any]] = field(default_factory=dict)
    config_ops: list[dict[str, Any]] = field(default_factory=list)
    #: ``(handle, lever label, old, new)`` for the proposal's title and rationale.
    changed: list[tuple[str, str, Any, Any]] = field(default_factory=list)

    @property
    def usage_changed(self) -> bool:
        return bool(self.usage_by_service or self.global_levers)

    def title(self) -> str:
        configs = [item for item in self.changed if item[0]]
        if len(configs) == 1:
            handle, label, _, new = configs[0]
            return f"Cost: {handle} {label.lower()} → {new}"
        handles = sorted({handle for handle, *_ in configs})
        return f"Cost scenario: {len(configs)} changes on {', '.join(handles[:3])}" + (
            "…" if len(handles) > 3 else ""  # noqa: PLR2004 - three names read well in a title
        )

    def summary(self) -> list[str]:
        return [f"{handle or 'workload'} {label}: {old} → {new}" for handle, label, old, new in self.changed]


def resolve_service(graph: ArchitectureGraphDTO, key: str) -> str:
    """A component id (``cmp_…``) or handle → the component id; 422 when it is not in the graph."""
    for node in graph.nodes:
        if key in {node.id, node.handle}:
            return node.id
    raise CostInputError(f"No component {key!r} in this architecture", paths=[f"services.{key}"])


def resolve_changes(
    graph: ArchitectureGraphDTO, data: CostInput, changes: ScenarioChanges
) -> ResolvedChanges:
    count = sum(len(values) for values in changes.services.values()) + len(changes.global_)
    if count > MAX_CHANGES:
        raise CostInputError(f"At most {MAX_CHANGES} lever changes per scenario", paths=["services"])
    resolved = ResolvedChanges()
    handles = {node.id: node.handle for node in graph.nodes}
    services = {service.id: service for service in data.services}

    for key, value in changes.global_.items():
        lever = find_global(key)
        if lever is None:
            raise CostInputError(f"Unknown workload lever {key!r}", paths=[f"global.{key}"])
        resolved.global_levers[key] = _coerce(lever, value, f"global.{key}")
        resolved.changed.append(("", lever.label, data.usage_overrides.get(key, "profile"), value))

    for raw_id, values in changes.services.items():
        component_id = resolve_service(graph, raw_id)
        service = services.get(component_id)
        if service is None:
            raise CostInputError(f"Component {raw_id!r} is not priced", paths=[f"services.{raw_id}"])
        config = dict(service.config)
        touched: set[str] = set()
        for key, value in values.items():
            lever = find_lever(service.type_key, key)
            if lever is None:
                raise CostInputError(
                    f"{service.type_key} has no cost lever {key!r}", paths=[f"services.{raw_id}.{key}"]
                )
            typed = _coerce(lever, value, f"services.{raw_id}.{key}")
            resolved.service_levers.setdefault(component_id, {})[key] = typed
            handle = handles.get(component_id, component_id)
            if lever.source == LeverSource.USAGE:
                resolved.usage_by_service.setdefault(component_id, {})[lever.path] = typed
                resolved.changed.append(
                    (handle, lever.label, service.usage.get(lever.path, "default"), typed)
                )
                continue
            old = get_path(config, lever.path)
            new = stored(lever, typed)
            if old == new:
                continue
            config = set_path(config, lever.path, new)
            touched.add(lever.path.split(".", 1)[0])
            resolved.changed.append((handle, lever.label, old if old is not None else "unset", typed))
        resolved.config_ops.extend(
            _update(component_id, attribute, config[attribute]) for attribute in sorted(touched)
        )
    return resolved


def _coerce(lever: Any, value: Any, path: str) -> Any:
    try:
        return coerce(lever, value)
    except ValueError as exc:
        raise CostInputError(str(exc), paths=[path]) from exc


def _update(component_id: str, attribute: str, value: Any) -> dict[str, Any]:
    path = "/overrides/" + attribute.replace("~", "~0").replace("/", "~1")
    return {"op": "component.update", "targetId": component_id, "path": path, "value": value}


__all__ = ["AppliedScenario", "ResolvedChanges", "ScenarioChanges", "resolve_changes", "resolve_service"]

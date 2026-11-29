"""Pure graph traversal over a head graph.

``blast_radius`` answers the question a proposal must answer before a human accepts it: *what else
does this touch?* Containment children, companions (``owned_by_id``) and inbound dependents,
transitively, deduplicated. Small graphs (a few hundred nodes) are traversed in memory on purpose:
one read, no recursive SQL.
"""

from collections import defaultdict
from collections.abc import Iterable
from uuid import UUID

from app.modules.warehouse.domain.repositories import LiveGraph
from app.modules.warehouse.domain.value_objects import Lifecycle


def blast_radius(graph: LiveGraph, seeds: Iterable[UUID]) -> set[UUID]:
    """Every live component reachable from ``seeds`` through containment, ownership or an edge."""
    components = {
        subject_id: component
        for subject_id, component in graph.components.items()
        if component.lifecycle != Lifecycle.DELETED
    }
    children: dict[UUID, set[UUID]] = defaultdict(set)
    owned: dict[UUID, set[UUID]] = defaultdict(set)
    dependents: dict[UUID, set[UUID]] = defaultdict(set)

    for subject_id, component in components.items():
        if component.parent_id is not None:
            children[component.parent_id].add(subject_id)
        if component.owned_by_id is not None:
            owned[component.owned_by_id].add(subject_id)
    for connection in graph.connections.values():
        if connection.lifecycle == Lifecycle.DELETED:
            continue
        dependents[connection.to_component_id].add(connection.from_component_id)

    reached: set[UUID] = set()
    queue = [seed for seed in seeds if seed in components]
    while queue:
        current = queue.pop()
        if current in reached:
            continue
        reached.add(current)
        queue.extend(children[current])
        queue.extend(owned[current])
        queue.extend(dependents[current])
    return reached


def descendants(graph: LiveGraph, parent_id: UUID) -> set[UUID]:
    """Containment children only (used to explain a refused removal)."""
    direct: dict[UUID, set[UUID]] = defaultdict(set)
    for subject_id, component in graph.components.items():
        if component.lifecycle == Lifecycle.DELETED:
            continue
        if component.parent_id is not None:
            direct[component.parent_id].add(subject_id)
    reached: set[UUID] = set()
    queue = list(direct[parent_id])
    while queue:
        current = queue.pop()
        if current in reached:
            continue
        reached.add(current)
        queue.extend(direct[current])
    return reached

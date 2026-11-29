"""What the warehouse needs to know about a catalog kind.

The catalog port returns a much richer object; the adapter reduces it to this snapshot. It lives in
the domain because the change-set validators (which may not import ``ports``) decide containment and
edge rules from it, and the ports layer may point *down* at the domain.
"""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ConnectionRuleSnapshot:
    """One allowed edge: direction, the other type key, the intents and the IAM actions."""

    direction: str
    kind: str
    intents: tuple[str, ...]
    actions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class KindSnapshot:
    type_key: str
    canonical_kind: str | None
    category: str | None
    kind_version: int
    allowed_parents: tuple[str, ...]
    connections: tuple[ConnectionRuleSnapshot, ...]
    companions: tuple[str, ...]
    required_attrs: tuple[str, ...]
    json_schema: dict[str, Any] | None

    def outbound_to(self, type_key: str) -> tuple[ConnectionRuleSnapshot, ...]:
        return tuple(
            rule for rule in self.connections if rule.direction == "outbound" and rule.kind == type_key
        )

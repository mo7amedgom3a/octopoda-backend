"""Findings → graph subjects.

The rendered Terraform address is the primary key into the version's components; the import-time
``sourceRefs`` address is a fallback for components whose address changed after import. There is no
fuzzy name matching: an unresolved finding stays architecture-level and visible.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class SourceMap:
    by_address: Mapping[str, UUID]
    by_source_address: Mapping[str, UUID]

    def component_for(self, address: str | None) -> UUID | None:
        if not address:
            return None
        return self.by_address.get(address) or self.by_source_address.get(address)

    @classmethod
    def from_plan(cls, addresses: Mapping[str, str], source_addresses: Mapping[str, str]) -> "SourceMap":
        return cls(
            by_address=_uuid_map(addresses),
            by_source_address=_uuid_map(source_addresses),
        )


def _uuid_map(values: Mapping[str, str]) -> dict[str, UUID]:
    result: dict[str, UUID] = {}
    for key, value in values.items():
        try:
            result[key] = UUID(value)
        except ValueError:
            continue
    return result


__all__ = ["SourceMap"]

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
        """Exact address first; then the bare resource address, so a finding reported as
        ``module.data.aws_s3_bucket.x`` or as ``aws_s3_bucket.x`` (a scanner reading the module folder
        on its own) both land on the component the module tree rendered as either form."""
        if not address:
            return None
        found = self.by_address.get(address) or self.by_source_address.get(address)
        if found is not None:
            return found
        bare = _bare(address)
        for key, value in self.by_address.items():
            if _bare(key) == bare:
                return value
        return None

    @classmethod
    def from_plan(cls, addresses: Mapping[str, str], source_addresses: Mapping[str, str]) -> "SourceMap":
        return cls(
            by_address=_uuid_map(addresses),
            by_source_address=_uuid_map(source_addresses),
        )


def _bare(address: str) -> str:
    """``module.a.module.b.aws_x.name`` → ``aws_x.name`` (index keys like ``[0]`` are kept)."""
    parts = address.split(".")
    while len(parts) > 2 and parts[0] == "module":  # noqa: PLR2004 - "module" + its name
        parts = parts[2:]
    return ".".join(parts)


def _uuid_map(values: Mapping[str, str]) -> dict[str, UUID]:
    result: dict[str, UUID] = {}
    for key, value in values.items():
        try:
            result[key] = UUID(value)
        except ValueError:
            continue
    return result


__all__ = ["SourceMap"]

"""Findings delta between two versions (pure).

A finding's ``fingerprint`` is stable across runs and versions (rule + subject + location), so the
delta is a set comparison of fingerprints:

- **new**: open in ``to``, not present (open or waived) in ``from``;
- **fixed**: open in ``from``, not present (open or waived) in ``to``;
- **unchanged**: open in both;
- **waived**: waived in ``to`` (an accepted risk, neither new nor fixed).

A finding that was waived in ``from`` and is open in ``to`` (the waiver lapsed) counts as
unchanged, not new: the risk was already known. Rows with status ``fixed`` are history and are
ignored on both sides.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from app.modules.evidence.domain.entities import Finding
from app.modules.evidence.domain.value_objects import FindingStatus
from app.shared.vocabulary import Severity

SEVERITY_ORDER: tuple[Severity, ...] = (
    Severity.CRITICAL,
    Severity.HIGH,
    Severity.MEDIUM,
    Severity.LOW,
    Severity.INFO,
)
_RANK = {severity: index for index, severity in enumerate(SEVERITY_ORDER)}


@dataclass(frozen=True, slots=True)
class FindingsDelta:
    new: tuple[Finding, ...] = ()
    fixed: tuple[Finding, ...] = ()
    unchanged: int = 0
    waived: int = 0
    new_by_severity: dict[str, int] = field(default_factory=dict)
    fixed_by_severity: dict[str, int] = field(default_factory=dict)


def diff_findings(before: Iterable[Finding], after: Iterable[Finding]) -> FindingsDelta:
    """Compare the findings of two versions; ``new``/``fixed`` are worst first."""
    old = _by_fingerprint(before)
    current = _by_fingerprint(after)
    new = [f for fp, f in current.items() if f.status == FindingStatus.OPEN and fp not in old]
    fixed = [f for fp, f in old.items() if f.status == FindingStatus.OPEN and fp not in current]
    unchanged = sum(1 for fp, f in current.items() if f.status == FindingStatus.OPEN and fp in old)
    waived = sum(1 for f in current.values() if f.status == FindingStatus.WAIVED)
    return FindingsDelta(
        new=tuple(sorted(new, key=_order)),
        fixed=tuple(sorted(fixed, key=_order)),
        unchanged=unchanged,
        waived=waived,
        new_by_severity=count_by_severity(new),
        fixed_by_severity=count_by_severity(fixed),
    )


def count_by_severity(findings: Iterable[Finding]) -> dict[str, int]:
    counts = {severity.value: 0 for severity in SEVERITY_ORDER}
    for finding in findings:
        counts[finding.severity.value] = counts.get(finding.severity.value, 0) + 1
    counts["total"] = sum(counts.values())
    return counts


def _by_fingerprint(findings: Iterable[Finding]) -> dict[str, Finding]:
    """Live findings only (open or waived); one per fingerprint (the unique index guarantees it
    per version; the worst wins if a caller passes duplicates)."""
    found: dict[str, Finding] = {}
    for finding in findings:
        if finding.status == FindingStatus.FIXED:
            continue
        kept = found.get(finding.fingerprint)
        if kept is None or _order(finding) < _order(kept):
            found[finding.fingerprint] = finding
    return found


def _order(finding: Finding) -> tuple[int, str, str]:
    return (_RANK.get(finding.severity, len(_RANK)), finding.rule_id, finding.fingerprint)


__all__ = ["SEVERITY_ORDER", "FindingsDelta", "count_by_severity", "diff_findings"]

"""Findings delta between versions (pure) and the version-range PR comment renderer."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from app.modules.evidence.domain.delta import diff_findings
from app.modules.evidence.domain.entities import Finding
from app.modules.evidence.domain.value_objects import FindingStatus, Tool
from app.modules.git_integration.domain.report import (
    RANGE_MARKER,
    edge_diff,
    range_verdict,
    render_range_comment,
)
from app.shared.vocabulary import Severity

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def finding(fingerprint: str, severity: str = "high", status: str = "open", rule: str = "R1") -> Finding:
    return Finding(
        org_id=uuid4(),
        evidence_id=uuid4(),
        architecture_id=uuid4(),
        version_id=uuid4(),
        rule_id=rule,
        tool=Tool.CHECKOV,
        severity=Severity(severity),
        title=f"title {fingerprint}",
        message="m",
        fingerprint=fingerprint,
        status=FindingStatus(status),
        first_seen_at=NOW,
        last_seen_at=NOW,
    )


def test_new_fixed_unchanged_and_waived() -> None:
    before = [finding("a"), finding("b", "low"), finding("c")]
    after = [finding("a"), finding("d", "critical"), finding("e", "medium"), finding("f", status="waived")]
    delta = diff_findings(before, after)
    assert [f.fingerprint for f in delta.new] == ["d", "e"]  # worst first
    assert [f.fingerprint for f in delta.fixed] == ["c", "b"]
    assert delta.unchanged == 1 and delta.waived == 1
    assert delta.new_by_severity["critical"] == 1 and delta.new_by_severity["total"] == 2
    assert delta.fixed_by_severity == {"critical": 0, "high": 1, "medium": 0, "low": 1, "info": 0, "total": 2}


def test_waiver_changes_are_neither_new_nor_fixed() -> None:
    # waived → open (waiver lapsed): already known, so unchanged; open → waived: accepted, not fixed
    delta = diff_findings(
        [finding("a", status="waived"), finding("b")], [finding("a"), finding("b", status="waived")]
    )
    assert delta.new == () and delta.fixed == ()
    assert delta.unchanged == 1 and delta.waived == 1


def test_fixed_rows_are_history_and_ignored() -> None:
    delta = diff_findings([finding("a", status="fixed")], [finding("a")])
    assert [f.fingerprint for f in delta.new] == ["a"]
    assert diff_findings([], []).new_by_severity["total"] == 0


def test_edge_diff_by_handles_and_intent() -> None:
    edge = lambda s, t, i: SimpleNamespace(source=s, target=t, intent=i)  # noqa: E731
    result = edge_diff(
        [edge("fn", "db", "reads_from")], [edge("fn", "db", "reads_writes"), edge("fn", "q", "publishes_to")]
    )
    assert result == {
        "added": ["fn → db (reads_writes)", "fn → q (publishes_to)"],
        "removed": ["fn → db (reads_from)"],
    }


def _report(**findings: object) -> dict[str, object]:
    return {
        "from": {"label": "v1"},
        "to": {"label": "v2"},
        "diff": {"added": ["archive"], "changed": [], "removed": []},
        "connections": {"added": [], "removed": []},
        "cost": {"fromCents": 1000, "toCents": 1550, "deltaCents": 550, "missing": []},
        "findings": {
            "complete": True,
            "missing": [],
            "newBySeverity": {"high": 0, "total": 0},
            "fixedBySeverity": {"total": 0},
            "unchanged": 0,
            "waived": 0,
            **findings,
        },
    }


def test_range_verdict() -> None:
    assert range_verdict(_report()) == "pass"
    assert range_verdict(_report(newBySeverity={"high": 1, "total": 1})) == "warn"
    assert range_verdict(_report(complete=False, missing=["v2"])) == "warn"
    assert range_verdict(_report(newBySeverity={"critical": 1, "total": 1})) == "fail"


def test_render_range_comment() -> None:
    report = _report(
        newBySeverity={"high": 1, "total": 1},
        fixedBySeverity={"total": 2},
        unchanged=3,
        topNew=[{"severity": "high", "ruleId": "CKV_AWS_21", "title": "Versioning", "component": "archive"}],
    )
    report["verdict"] = range_verdict(report)
    text = render_range_comment(report, architecture="orders-api", links={"Diff": "/d"})
    assert text.startswith(RANGE_MARKER)
    assert "### ⚠️ Octopoda · `orders-api` · v1 → v2" in text
    assert "| Components added | 1 | `archive` |" in text
    assert "**Cost** $10.00 → $15.50 / month (+$5.50)" in text
    assert "**Findings** 1 new (1 high) · 2 fixed · 3 unchanged" in text
    assert "| high | `CKV_AWS_21` Versioning | archive |" in text
    assert text.rstrip().endswith("[Diff](/d)")


def test_render_range_comment_without_changes_or_scans() -> None:
    report = _report(complete=False, missing=["v2"])
    report["diff"] = {"added": [], "changed": [], "removed": []}
    report["cost"] = {"fromCents": 1000, "toCents": None, "deltaCents": None, "missing": ["v2"]}
    text = render_range_comment(report, architecture="a")
    assert "No component or connection changes." in text
    assert "**Cost** not estimated for v2" in text
    assert "Not scanned yet: v2" in text

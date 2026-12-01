"""Shared construction of normalized findings/evidence for all tool adapters.

Each normalizer maps its tool's native fields into these drafts. Keeping the fingerprint, evidence
key and target list in one place makes Checkov/Trivy/TFLint/OPA behave identically: a finding is
one graph subject + rule + location, and re-running a scan reuses the same evidence ids.
"""

from typing import Any

from app.modules.evidence.application.normalizers.base import (
    NORMALIZER_VERSION,
    EvidenceDraft,
    FindingDraft,
    RunContext,
    TargetRef,
    canonical_key,
    digest,
)
from app.modules.evidence.application.targets import SourceMap
from app.modules.evidence.domain.value_objects import EvidenceType, TargetType, Tool
from app.shared.vocabulary import Severity


def draft_finding(
    *,
    context: RunContext,
    source_map: SourceMap,
    tool: Tool,
    rule_id: str,
    severity: Severity,
    title: str,
    message: str,
    address: str | None = None,
    file: str | None = None,
    line: int | None = None,
    frameworks: tuple[str, ...] = (),
    extra: dict[str, Any] | None = None,
) -> tuple[FindingDraft, EvidenceDraft]:
    component_id = source_map.component_for(address)
    subject_type = TargetType.COMPONENT if component_id is not None else TargetType.ARCHITECTURE
    subject_id = component_id if component_id is not None else context.architecture_id
    fingerprint = digest(
        f"{tool.value}:{rule_id}:{subject_type.value}:{subject_id}:{file or ''}:{line or ''}"
    )
    payload: dict[str, Any] = {
        "ruleId": rule_id,
        "tool": tool.value,
        "severity": severity.value,
        "title": title,
        "message": message,
        "componentId": str(component_id) if component_id is not None else None,
        "file": file,
        "line": line,
        "frameworks": list(frameworks),
        "sourceVersion": context.source_version,
        "normalizerVersion": NORMALIZER_VERSION,
    }
    if extra:
        payload.update({key: value for key, value in extra.items() if value is not None})
    key = canonical_key({"tool": tool.value, "payload": payload})
    targets = [
        TargetRef(TargetType.ARCHITECTURE, context.architecture_id),
    ]
    if context.version_id is not None:
        targets.append(TargetRef(TargetType.VERSION, context.version_id))
    if component_id is not None:
        targets.append(TargetRef(TargetType.COMPONENT, component_id))
    finding = FindingDraft(
        rule_id=rule_id,
        tool=tool,
        severity=severity,
        title=title,
        message=message,
        component_id=component_id,
        connection_id=None,
        file=file,
        line=line,
        frameworks=frameworks,
        fingerprint=fingerprint,
        payload=payload,
        evidence_key=key,
    )
    evidence = EvidenceDraft(
        type=EvidenceType.FINDING,
        source=tool.value,
        source_version=context.source_version,
        idempotency_key=key,
        payload=payload,
        targets=tuple(targets),
    )
    return finding, evidence


__all__ = ["draft_finding"]

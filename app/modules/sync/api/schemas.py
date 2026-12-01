"""Sync API schemas (camelCase, public ids)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from app.core.ids import IdPrefix, encode
from app.modules.sync.domain.value_objects import AdapterManifest
from app.modules.sync.ports.inbound import AdapterHealthDTO, AttemptDTO, ProjectHealthDTO


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class AttemptOut(ApiModel):
    id: str
    component: str
    trigger: str
    status: str
    started_at: datetime
    finished_at: datetime | None
    change_set_id: str | None
    evidence_ids: list[str]
    error: dict[str, Any] | None

    @classmethod
    def of(cls, dto: AttemptDTO) -> AttemptOut:
        return cls(
            id=encode(IdPrefix.SYNC_ATTEMPT, dto.id),
            component=dto.component,
            trigger=dto.trigger,
            status=dto.status,
            started_at=dto.started_at,
            finished_at=dto.finished_at,
            change_set_id=encode(IdPrefix.CHANGE_SET, dto.change_set_id) if dto.change_set_id else None,
            evidence_ids=[encode(IdPrefix.EVIDENCE, item) for item in dto.evidence_ids],
            error=dto.error,
        )


class AdapterHealthOut(ApiModel):
    component: str
    display_name: str
    direction: str
    status: str
    reasons: list[str]
    running: bool
    last_attempt_at: datetime | None
    last_success_at: datetime | None
    lag_seconds: int | None
    expected_interval_seconds: int | None
    coverage: dict[str, Any] | None
    last_attempt: AttemptOut | None

    @classmethod
    def of(cls, dto: AdapterHealthDTO) -> AdapterHealthOut:
        return cls(
            component=dto.component,
            display_name=dto.display_name,
            direction=dto.direction,
            status=dto.status,
            reasons=list(dto.reasons),
            running=dto.running,
            last_attempt_at=dto.last_attempt_at,
            last_success_at=dto.last_success_at,
            lag_seconds=dto.lag_seconds,
            expected_interval_seconds=dto.expected_interval_seconds,
            coverage=dto.coverage,
            last_attempt=AttemptOut.of(dto.last_attempt) if dto.last_attempt else None,
        )


class ProjectHealthOut(ApiModel):
    project_id: str
    status: str
    checked_at: datetime
    adapters: list[AdapterHealthOut]

    @classmethod
    def of(cls, dto: ProjectHealthDTO) -> ProjectHealthOut:
        return cls(
            project_id=encode(IdPrefix.PROJECT, dto.project_id),
            status=dto.status,
            checked_at=dto.checked_at,
            adapters=[AdapterHealthOut.of(adapter) for adapter in dto.adapters],
        )


class AttemptPageOut(ApiModel):
    data: list[AttemptOut]
    next_cursor: str | None


class AdapterManifestOut(ApiModel):
    component: str
    display_name: str
    description: str | None
    direction: str
    write_mode: str
    authority: str | None
    triggers: list[str]
    capabilities: list[str]
    expected_interval_seconds: int | None
    enabled: bool

    @classmethod
    def of(cls, manifest: AdapterManifest) -> AdapterManifestOut:
        return cls(
            component=manifest.component,
            display_name=manifest.display_name,
            description=manifest.description,
            direction=manifest.direction.value,
            write_mode=manifest.write_mode.value,
            authority=manifest.authority.value if manifest.authority else None,
            triggers=list(manifest.triggers),
            capabilities=list(manifest.capabilities),
            expected_interval_seconds=manifest.expected_interval_seconds,
            enabled=manifest.enabled,
        )

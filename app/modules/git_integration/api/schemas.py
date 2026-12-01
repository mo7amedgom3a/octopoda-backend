"""Git integration API schemas (camelCase, public ids)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.core.ids import IdPrefix, encode
from app.modules.git_integration.application.runner import public_sync_id
from app.modules.git_integration.domain.entities import CiSync, Repository


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class ApiInput(ApiModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class ConnectIn(ApiInput):
    provider: str = Field(
        default="mock", max_length=16, description="mock (fixtures) — github lands in phase 2"
    )
    full_name: str = Field(min_length=3, max_length=200, pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    branch: str = Field(default="main", min_length=1, max_length=200)
    root_path: str = Field(default=".", max_length=500)


class StartSyncIn(ApiInput):
    branch: str | None = Field(default=None, max_length=200)


class RepositoryOut(ApiModel):
    provider: str
    full_name: str
    branch: str
    root_path: str
    architecture_id: str | None
    connected_at: datetime

    @classmethod
    def of(cls, repository: Repository) -> RepositoryOut:
        return cls(
            provider=repository.provider.value,
            full_name=repository.full_name,
            branch=repository.default_branch,
            root_path=repository.root_path,
            architecture_id=(
                encode(IdPrefix.ARCHITECTURE, repository.architecture_id)
                if repository.architecture_id
                else None
            ),
            connected_at=repository.updated_at,
        )


class SyncOut(ApiModel):
    id: str
    status: str
    verdict: str | None
    repository: str
    branch: str | None
    commit_sha: str | None
    created_at: datetime
    report: dict[str, Any]

    @classmethod
    def of(cls, ci_sync: CiSync, repository: Repository) -> SyncOut:
        report = {key: value for key, value in (ci_sync.report or {}).items() if key != "requestedBy"}
        return cls(
            id=public_sync_id(ci_sync.id),
            status=str(report.get("status", "queued")),
            verdict=ci_sync.verdict.value if ci_sync.verdict else None,
            repository=repository.full_name,
            branch=ci_sync.branch,
            commit_sha=ci_sync.commit_sha or None,
            created_at=ci_sync.created_at,
            report=report,
        )


class SyncPageOut(ApiModel):
    data: list[SyncOut]
    next_cursor: str | None


class CommentOut(ApiModel):
    markdown: str


class RangeCommentOut(ApiModel):
    """The PR comment between two versions plus the structured report it was rendered from."""

    markdown: str
    report: dict[str, Any]


class SourcesOut(ApiModel):
    providers: dict[str, list[str]]

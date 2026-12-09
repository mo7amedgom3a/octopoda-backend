"""FastAPI APIRouter for versions: history, a graph rebuilt from a manifest, diff and restore.

The version is decoded from the path and checked against the architecture in it, so a `ver_` id from
another architecture is a 404 rather than a cross-architecture read.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Query, status

from app.api.deps import ArchitectureContext, VersionsServiceDep
from app.core.errors import NotFoundError
from app.core.ids import IdPrefix, decode, encode
from app.modules.versions.api import schemas
from app.modules.versions.application.dto import ArchitectureScope, VersionDiff, VersionView
from app.modules.versions.application.policy import ERROR_NOT_FOUND
from app.modules.versions.domain.entities import Version
from app.modules.versions.ports.outbound import RevisionDoc
from app.shared.pagination import DEFAULT_LIMIT, MAX_LIMIT

router = APIRouter(tags=["versions"])

LimitParam = Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Page size")]
VersionPath = Annotated[str, Path(min_length=1, max_length=64, description="Version public id (ver_…)")]
SeqParam = Annotated[int, Query(ge=1, description="Version sequence number (v1 = 1)")]
FromSeq = Annotated[int, Query(alias="from", ge=1, description="Older version seq")]
ToSeq = Annotated[int, Query(alias="to", ge=1, description="Newer version seq")]


@router.get(
    "/architectures/{architecture}/versions",
    response_model=schemas.VersionPageOut,
    response_model_by_alias=True,
    summary="Version history, newest first",
)
async def list_versions(
    resolved: ArchitectureContext,
    service: VersionsServiceDep,
    *,
    limit: LimitParam = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> schemas.VersionPageOut:
    page = await service.list_versions(resolved.actor, _scope(resolved), cursor=cursor, limit=limit)
    return schemas.VersionPageOut(
        data=[_version(version) for version in page.data], next_cursor=page.next_cursor
    )


@router.get(
    "/architectures/{architecture}/versions/{version}",
    response_model=schemas.VersionGraphOut,
    response_model_by_alias=True,
    summary="One version and the graph rebuilt from its manifest",
)
async def get_version(
    resolved: ArchitectureContext, service: VersionsServiceDep, version: VersionPath
) -> schemas.VersionGraphOut:
    found = await _load(resolved, service, version)
    view = await service.get_version(resolved.actor, _scope(resolved), found)
    return _graph(view)


@router.get(
    "/architectures/{architecture}/diff",
    response_model=schemas.DiffOut,
    response_model_by_alias=True,
    summary="Compare two versions: added / changed / removed (changed = a different revision)",
)
async def diff_versions(
    resolved: ArchitectureContext,
    service: VersionsServiceDep,
    *,
    from_seq: FromSeq,
    to_seq: ToSeq,
) -> schemas.DiffOut:
    result = await service.diff(resolved.actor, _scope(resolved), from_seq=from_seq, to_seq=to_seq)
    return _diff(result)


@router.post(
    "/architectures/{architecture}/versions/{version}/restore",
    response_model=schemas.RestoreOut,
    response_model_by_alias=True,
    status_code=status.HTTP_201_CREATED,
    summary="Restore a version as a proposal (never overwrites the head)",
    responses={400: {"description": "Nothing to restore: the head already matches"}},
)
async def restore_version(
    resolved: ArchitectureContext,
    service: VersionsServiceDep,
    version: VersionPath,
    body: schemas.RestoreIn | None = None,
) -> schemas.RestoreOut:
    found = await _load(resolved, service, version)
    result = await service.restore(
        resolved.actor,
        _scope(resolved),
        found,
        title=body.title if body is not None else None,
    )
    return schemas.RestoreOut(
        proposal_id=encode(IdPrefix.PROPOSAL, result.proposal_id),
        change_set_id=encode(IdPrefix.CHANGE_SET, result.change_set_id),
        ops=result.ops,
    )


# --- helpers ----------------------------------------------------------------------------------


async def _load(resolved: ArchitectureContext, service: VersionsServiceDep, public: str) -> Version:
    try:
        version_id = decode(public, IdPrefix.VERSION)
    except ValueError as exc:
        raise NotFoundError("Version not found", code=ERROR_NOT_FOUND) from exc
    found = await service.load(version_id)
    if found is None or found.architecture_id != resolved.architecture.id:
        raise NotFoundError("Version not found", code=ERROR_NOT_FOUND)
    return found


def _scope(resolved: ArchitectureContext) -> ArchitectureScope:
    return ArchitectureScope(
        org_id=resolved.actor.org_id,
        project_id=resolved.project.id,
        architecture_id=resolved.architecture.id,
    )


def _version(version: Version) -> schemas.VersionOut:
    return schemas.VersionOut(
        id=encode(IdPrefix.VERSION, version.id),
        architecture_id=encode(IdPrefix.ARCHITECTURE, version.architecture_id),
        seq=version.seq,
        label=version.label,
        parent_version_id=_encode(IdPrefix.VERSION, version.parent_version_id),
        change_set_id=_encode(IdPrefix.CHANGE_SET, version.change_set_id),
        graph_revision=version.graph_revision,
        status=version.status,
        message=version.message,
        graph_hash=version.graph_hash,
        source_commit=version.source_commit,
        created_by=schemas.ActorOut(
            type=version.created_by.type.value,
            id=version.created_by.id,
            name=version.created_by.name,
            client=version.created_by.client,
        ),
        created_at=version.created_at,
    )


def _graph(view: VersionView) -> schemas.VersionGraphOut:
    """The version graph with references resolved to public ids.

    Revision documents store raw UUIDs for ``parentId`` and the connection endpoints. The read-only
    version canvas needs the same public ids the live view and the diff use, so resolve them here
    instead of leaking UUIDs to the client.
    """
    components = {str(doc.subject_id): encode(IdPrefix.COMPONENT, doc.subject_id) for doc in view.components}
    return schemas.VersionGraphOut(
        version=_version(view.version),
        components=[_component(doc, components) for doc in view.components],
        connections=[_connection(doc, components) for doc in view.connections],
    )


def _component(doc: RevisionDoc, components: dict[str, str]) -> schemas.RevisionOut:
    document = dict(doc.document)
    parent = document.get("parentId")
    if isinstance(parent, str) and parent in components:
        document["parentId"] = components[parent]
    return _revision(IdPrefix.COMPONENT, doc, document)


def _connection(doc: RevisionDoc, components: dict[str, str]) -> schemas.RevisionOut:
    document = dict(doc.document)
    for key in ("fromId", "toId"):
        endpoint = document.get(key)
        if isinstance(endpoint, str) and endpoint in components:
            document[key] = components[endpoint]
    return _revision(IdPrefix.EDGE, doc, document)


def _revision(
    prefix: IdPrefix, doc: RevisionDoc, document: dict[str, object] | None = None
) -> schemas.RevisionOut:
    return schemas.RevisionOut(
        id=encode(prefix, doc.subject_id),
        document=doc.document if document is None else document,
    )


def _diff(result: VersionDiff) -> schemas.DiffOut:
    return schemas.DiffOut(
        from_seq=result.from_seq,
        to_seq=result.to_seq,
        components=_section(
            IdPrefix.COMPONENT,
            result.components.added,
            result.components.changed,
            result.components.removed,
        ),
        connections=_section(
            IdPrefix.EDGE,
            result.connections.added,
            result.connections.changed,
            result.connections.removed,
        ),
    )


def _section(
    prefix: IdPrefix,
    added: tuple[UUID, ...],
    changed: tuple[UUID, ...],
    removed: tuple[UUID, ...],
) -> schemas.ManifestDiffOut:
    return schemas.ManifestDiffOut(
        added=[encode(prefix, item) for item in added],
        changed=[encode(prefix, item) for item in changed],
        removed=[encode(prefix, item) for item in removed],
    )


def _encode(prefix: IdPrefix, value: UUID | None) -> str | None:
    return None if value is None else encode(prefix, value)

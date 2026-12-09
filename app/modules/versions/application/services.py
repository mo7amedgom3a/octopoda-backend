"""Versions use cases.

Two entry points:

- :class:`VersionRecorder` implements ``VersionsPort`` and is called by the warehouse **inside** the
  apply transaction, so a version and the graph revision that produced it commit together.
- :class:`VersionsService` is the read/restore surface (history, a graph rebuilt from a manifest,
  diff, restore-as-proposal).

A version is never updated: the repository has ``insert`` and nothing else.
"""

from datetime import datetime
from uuid import UUID

from app.core.errors import NotFoundError, OctopodaError
from app.core.ids import IdPrefix, decode, encode
from app.modules.versions.application import policy
from app.modules.versions.application.dto import (
    ArchitectureScope,
    ManifestDiff,
    RestoreView,
    VersionDiff,
    VersionPage,
    VersionView,
)
from app.modules.versions.application.restore import build_restore_ops
from app.modules.versions.domain.entities import Version
from app.modules.versions.domain.repositories import VersionRepository
from app.modules.versions.domain.value_objects import VersionManifest, VersionStatus
from app.modules.versions.ports.inbound import (
    RevisionSlice,
    VersionDTO,
    VersionHeadDTO,
    VersionRecord,
    VersionSnapshotDTO,
)
from app.modules.versions.ports.outbound import WarehouseReader
from app.shared.authz import ActorContext
from app.shared.pagination import CursorKey, clamp_limit, decode_cursor, encode_cursor

#: Bumped when the stored revision document changes shape; mirrored from the warehouse.
SCHEMA_VERSION = "1"
MAX_SEQ_DIGITS = 9


class VersionRecorder:
    """``VersionsPort``: one version per applied change set, in the caller's transaction."""

    def __init__(self, versions: VersionRepository) -> None:
        self._versions = versions

    async def record_version(self, record: VersionRecord) -> VersionDTO:
        latest = await self._versions.latest(record.org_id, record.architecture_id)
        seq = latest.seq + 1 if latest is not None else 1
        version = Version(
            org_id=record.org_id,
            project_id=record.project_id,
            architecture_id=record.architecture_id,
            seq=seq,
            label=f"v{seq}",
            parent_version_id=latest.id if latest is not None else None,
            change_set_id=record.change_set_id,
            graph_revision=record.graph_revision,
            status=VersionStatus.READY,
            message=record.message,
            manifest=VersionManifest(components=record.components, connections=record.connections),
            graph_hash=record.graph_hash,
            schema_version=SCHEMA_VERSION,
            created_by=record.actor,
        )
        await self._versions.insert(version)
        return VersionDTO(
            id=version.id,
            architecture_id=version.architecture_id,
            seq=version.seq,
            label=version.label,
            graph_revision=version.graph_revision,
            status=version.status.value,
            created_at=version.created_at,
        )


class VersionsService:
    def __init__(self, versions: VersionRepository, warehouse: WarehouseReader) -> None:
        self._versions = versions
        self._warehouse = warehouse

    # --- reads -----------------------------------------------------------------------------

    async def load(self, version_id: UUID) -> Version | None:
        """Tenancy-free lookup for the composition root."""
        return await self._versions.get(version_id)

    async def list_versions(
        self, actor: ActorContext, scope: ArchitectureScope, *, cursor: str | None, limit: int
    ) -> VersionPage:
        policy.require_read(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        page_size = clamp_limit(limit)
        rows = await self._versions.find(
            scope.org_id, scope.architecture_id, after=_cursor_key(cursor), limit=page_size + 1
        )
        page, has_more = rows[:page_size], len(rows) > page_size
        next_cursor = (
            encode_cursor(page[-1].created_at, encode(IdPrefix.VERSION, page[-1].id))
            if has_more and page
            else None
        )
        return VersionPage(data=tuple(page), next_cursor=next_cursor)

    async def get_version(
        self, actor: ActorContext, scope: ArchitectureScope, version: Version
    ) -> VersionView:
        policy.require_read(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        return await self._view(scope, version)

    async def latest(self, org_id: UUID, architecture_id: UUID) -> VersionDTO | None:
        """``VersionCommits.latest``: the newest version of the architecture."""
        version = await self._versions.latest(org_id, architecture_id)
        return _dto(version) if version is not None else None

    async def link_commit(self, org_id: UUID, architecture_id: UUID, version_id: UUID, sha: str) -> bool:
        """``VersionCommits.link_commit``: write ``source_commit`` once (GI-4)."""
        version = await self._versions.get(version_id)
        if (
            version is None
            or version.org_id != org_id
            or version.architecture_id != architecture_id
            or version.source_commit
        ):
            return False
        return await self._versions.set_source_commit(version_id, sha[:64])

    async def revision_of(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> int | None:
        """``VersionCommits.revision_of``."""
        version = await self._versions.get(version_id)
        if version is None or version.org_id != org_id or version.architecture_id != architecture_id:
            return None
        return version.graph_revision

    async def resolve(self, org_id: UUID, architecture_id: UUID, ref: str) -> VersionDTO | None:
        """``VersionLookup``: ``ver_…``, ``3`` or ``v3`` → the version, tenancy-checked."""
        version = await self._lookup(org_id, architecture_id, ref.strip())
        if version is None or version.org_id != org_id or version.architecture_id != architecture_id:
            return None
        return _dto(version)

    async def _lookup(self, org_id: UUID, architecture_id: UUID, ref: str) -> Version | None:
        number = ref.removeprefix("v")
        if number.isdigit() and len(number) <= MAX_SEQ_DIGITS:
            return await self._versions.get_by_seq(org_id, architecture_id, int(number))
        try:
            return await self._versions.get(decode(ref, IdPrefix.VERSION))
        except ValueError:
            return None

    async def quiet_heads(
        self, *, created_after: datetime, created_before: datetime, limit: int
    ) -> list[VersionHeadDTO]:
        """``VersionHeads``: latest version per architecture, only once it has gone quiet."""
        latest = await self._versions.latest_per_architecture(created_after=created_after, limit=limit)
        return [
            VersionHeadDTO(
                org_id=version.org_id,
                project_id=version.project_id,
                architecture_id=version.architecture_id,
                version_id=version.id,
                seq=version.seq,
                label=version.label,
                created_at=version.created_at,
                component_ids=frozenset(version.manifest.components),
                connection_ids=frozenset(version.manifest.connections),
            )
            for version in latest
            if version.created_at <= created_before
        ]

    async def snapshot(
        self, org_id: UUID, architecture_id: UUID, version_id: UUID
    ) -> VersionSnapshotDTO | None:
        """Tenancy-checked read for the composition root: the caller already authorized itself."""
        version = await self._versions.get(version_id)
        if version is None or version.org_id != org_id or version.architecture_id != architecture_id:
            return None
        manifest = version.manifest
        revision_ids = [*manifest.components.values(), *manifest.connections.values()]
        documents = await self._warehouse.revisions(org_id, architecture_id, revision_ids)
        return VersionSnapshotDTO(
            version=_dto(version),
            parent_version_id=version.parent_version_id,
            graph_revision=version.graph_revision,
            graph_hash=version.graph_hash,
            components=[
                RevisionSlice(
                    revision_id=document.revision_id,
                    subject_id=document.subject_id,
                    subject_type=document.subject_type,
                    document=document.document,
                )
                for document in documents
                if document.subject_type == "component"
            ],
            connections=[
                RevisionSlice(
                    revision_id=document.revision_id,
                    subject_id=document.subject_id,
                    subject_type=document.subject_type,
                    document=document.document,
                )
                for document in documents
                if document.subject_type != "component"
            ],
        )

    async def diff(
        self, actor: ActorContext, scope: ArchitectureScope, *, from_seq: int, to_seq: int
    ) -> VersionDiff:
        policy.require_read(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        older = await self._by_seq(scope, from_seq)
        newer = await self._by_seq(scope, to_seq)
        return VersionDiff(
            from_seq=from_seq,
            to_seq=to_seq,
            components=_compare(older.manifest.components, newer.manifest.components),
            connections=_compare(older.manifest.connections, newer.manifest.connections),
        )

    # --- restore ---------------------------------------------------------------------------

    async def restore(
        self,
        actor: ActorContext,
        scope: ArchitectureScope,
        version: Version,
        *,
        title: str | None = None,
    ) -> RestoreView:
        """Rebuild the version's graph as a **proposal**; the head is untouched until accepted."""
        policy.require_write(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        view = await self._view(scope, version)
        current = await self._warehouse.current_graph(scope.org_id, scope.architecture_id)
        if current is None:
            raise NotFoundError("Architecture not found", code=policy.ERROR_NOT_FOUND)
        ops = build_restore_ops(current, [*view.components, *view.connections])
        if not ops:
            raise OctopodaError(
                "This version already matches the head",
                code="OCTO_VER_400_NOTHING_TO_RESTORE",
                status_code=400,
            )
        reference = await self._warehouse.propose(
            actor,
            scope.org_id,
            scope.architecture_id,
            base_revision=current.revision,
            title=title or f"Restore {version.label}",
            rationale=f"Restore of {version.label} (graph revision {version.graph_revision})",
            ops=ops,
        )
        if reference is None:
            raise NotFoundError("Architecture not found", code=policy.ERROR_NOT_FOUND)
        return RestoreView(
            proposal_id=reference.proposal_id,
            change_set_id=reference.change_set_id,
            ops=len(ops),
        )

    # --- internals -------------------------------------------------------------------------

    async def _view(self, scope: ArchitectureScope, version: Version) -> VersionView:
        manifest = version.manifest
        revision_ids = [*manifest.components.values(), *manifest.connections.values()]
        documents = await self._warehouse.revisions(scope.org_id, scope.architecture_id, revision_ids)
        components = tuple(doc for doc in documents if doc.subject_type == "component")
        connections = tuple(doc for doc in documents if doc.subject_type == "connection")
        return VersionView(version=version, components=components, connections=connections)

    async def _by_seq(self, scope: ArchitectureScope, seq: int) -> Version:
        version = await self._versions.get_by_seq(scope.org_id, scope.architecture_id, seq)
        if version is None:
            raise NotFoundError(f"Version v{seq} not found", code=policy.ERROR_NOT_FOUND)
        return version


# --- helpers ----------------------------------------------------------------------------------


def _dto(version: Version) -> VersionDTO:
    return VersionDTO(
        id=version.id,
        architecture_id=version.architecture_id,
        seq=version.seq,
        label=version.label,
        graph_revision=version.graph_revision,
        status=version.status.value,
        created_at=version.created_at,
        source_commit=version.source_commit,
    )


def _compare(before: dict[UUID, UUID], after: dict[UUID, UUID]) -> ManifestDiff:
    """``changed`` means the same subject points at a different revision (a rename counts)."""
    return ManifestDiff(
        added=tuple(sorted(after.keys() - before.keys(), key=str)),
        removed=tuple(sorted(before.keys() - after.keys(), key=str)),
        changed=tuple(
            sorted(
                (
                    subject
                    for subject, revision in after.items()
                    if subject in before and before[subject] != revision
                ),
                key=str,
            )
        ),
    )


def _cursor_key(cursor: str | None) -> CursorKey | None:
    if cursor is None:
        return None
    try:
        created_at, public_id = decode_cursor(cursor)
        return created_at, decode(public_id, IdPrefix.VERSION)
    except ValueError as exc:
        raise OctopodaError(
            "Malformed cursor", code="OCTO_VER_422_CURSOR", status_code=422, paths=["cursor"]
        ) from exc

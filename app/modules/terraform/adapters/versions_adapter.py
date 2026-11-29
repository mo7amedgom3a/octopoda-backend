"""``VersionSnapshots`` over the versions module's read port."""

from uuid import UUID

from app.modules.terraform.ports.outbound import RevisionDocument, VersionSnapshot
from app.modules.versions.ports.inbound import VersionSnapshots as VersionsInbound


class VersionsSnapshotAdapter:
    def __init__(self, versions: VersionsInbound) -> None:
        self._versions = versions

    async def snapshot(self, org_id: UUID, architecture_id: UUID, version_id: UUID) -> VersionSnapshot | None:
        dto = await self._versions.snapshot(org_id, architecture_id, version_id)
        if dto is None:
            return None
        return VersionSnapshot(
            version_id=dto.version.id,
            architecture_id=dto.version.architecture_id,
            seq=dto.version.seq,
            label=dto.version.label,
            graph_revision=dto.graph_revision,
            graph_hash=dto.graph_hash,
            status=dto.version.status,
            parent_version_id=dto.parent_version_id,
            components=[
                RevisionDocument(
                    revision_id=document.revision_id,
                    subject_id=document.subject_id,
                    subject_type=document.subject_type,
                    document=document.document,
                )
                for document in dto.components
            ],
            connections=[
                RevisionDocument(
                    revision_id=document.revision_id,
                    subject_id=document.subject_id,
                    subject_type=document.subject_type,
                    document=document.document,
                )
                for document in dto.connections
            ],
        )


__all__ = ["VersionsSnapshotAdapter"]

"""`VersionsPort` over the versions module's inbound port.

The warehouse hands over a finished manifest and graph hash, so versions never has to read the
graph to create a version: the snapshot is a side effect of the apply, in the same transaction.
"""

from uuid import UUID

from app.modules.versions.ports.inbound import VersionRecord as VersionsDocument
from app.modules.versions.ports.inbound import VersionsPort as VersionsInbound
from app.modules.warehouse.ports.outbound import VersionRecord


class VersionsRecorder:
    def __init__(self, versions: VersionsInbound) -> None:
        self._versions = versions

    async def record_version(self, record: VersionRecord) -> UUID | None:
        version = await self._versions.record_version(
            VersionsDocument(
                org_id=record.org_id,
                project_id=record.project_id,
                architecture_id=record.architecture_id,
                graph_revision=record.graph_revision,
                graph_hash=record.graph_hash,
                change_set_id=record.change_set_id,
                components=record.components,
                connections=record.connections,
                actor=record.actor,
                message=record.message,
            )
        )
        return version.id if version is not None else None

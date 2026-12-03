"""Execution value objects: workspace status machine, profiles and image keys.

Profiles and image keys are *names*; the Go execution engine maps them to runtime, limits and image
references from its own server-side configuration. Nothing here is a raw runtime setting.
"""

from enum import StrEnum


class WorkspaceStatus(StrEnum):
    PENDING = "pending"
    PROVISIONING = "provisioning"
    READY = "ready"
    STOPPING = "stopping"
    STOPPED = "stopped"
    DELETING = "deleting"
    DELETED = "deleted"
    FAILED = "failed"


#: Allowed transitions. ``STOPPED -> PROVISIONING`` is a restart; ``FAILED -> DELETING`` cleans up.
TRANSITIONS: dict[WorkspaceStatus, frozenset[WorkspaceStatus]] = {
    WorkspaceStatus.PENDING: frozenset(
        {WorkspaceStatus.PROVISIONING, WorkspaceStatus.FAILED, WorkspaceStatus.DELETING}
    ),
    WorkspaceStatus.PROVISIONING: frozenset(
        {WorkspaceStatus.READY, WorkspaceStatus.FAILED, WorkspaceStatus.DELETING}
    ),
    WorkspaceStatus.READY: frozenset(
        {WorkspaceStatus.STOPPING, WorkspaceStatus.DELETING, WorkspaceStatus.FAILED}
    ),
    WorkspaceStatus.STOPPING: frozenset(
        {WorkspaceStatus.STOPPED, WorkspaceStatus.FAILED, WorkspaceStatus.DELETING}
    ),
    WorkspaceStatus.STOPPED: frozenset({WorkspaceStatus.PROVISIONING, WorkspaceStatus.DELETING}),
    WorkspaceStatus.DELETING: frozenset({WorkspaceStatus.DELETED, WorkspaceStatus.FAILED}),
    WorkspaceStatus.FAILED: frozenset({WorkspaceStatus.DELETING, WorkspaceStatus.DELETED}),
    WorkspaceStatus.DELETED: frozenset(),
}

#: Statuses that hold (or may hold) node resources; they count against the org's limit.
ACTIVE_STATUSES: frozenset[WorkspaceStatus] = frozenset(
    {
        WorkspaceStatus.PENDING,
        WorkspaceStatus.PROVISIONING,
        WorkspaceStatus.READY,
        WorkspaceStatus.STOPPING,
        WorkspaceStatus.STOPPED,
        WorkspaceStatus.DELETING,
    }
)


def can_transition(current: WorkspaceStatus, target: WorkspaceStatus) -> bool:
    return target in TRANSITIONS[current]


class Profile(StrEnum):
    """Resource profiles exposed to users (sizes are defined by the engine)."""

    SMALL = "small"
    MEDIUM = "medium"


class ImageKey(StrEnum):
    """Allowlisted sandbox images (references are defined by the engine)."""

    BASE = "base"
    TERRAFORM = "terraform"
    #: Ephemeral scan image (OpenTofu + Checkov); used by ``SandboxRunWorkflow`` only.
    SCANNER = "scanner"
    #: Interactive Terraform workbench: OpenTofu, Checkov, TFLint and an offline provider mirror,
    #: so ``tofu init -backend=false`` and ``validate`` work in a sandbox with no network.
    WORKBENCH = "workbench"


class WorkspaceSignal(StrEnum):
    """Signals the lifecycle workflow accepts."""

    STOP = "stop"
    START = "start"
    DELETE = "delete"

"""Where a binding stands between the platform and its repository (pure).

``in_sync``         the head version is what was last exported, and the watched branch is at the
                    commit last imported (or exported).
``platform_ahead``  versions were applied since the last export, or the last export's sync PR is not
                    merged yet (the default branch does not hold it).
``git_ahead``       the branch moved past the last imported commit (a sync is pending or running).
``diverged``        both moved, or a repository change could not be applied (a conflict proposal).
``unlinked``        nothing was exported or imported yet.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from app.modules.git_integration.domain.entities import Repository
from app.modules.git_integration.ports.outbound import HeadVersion

IN_SYNC = "in_sync"
PLATFORM_AHEAD = "platform_ahead"
GIT_AHEAD = "git_ahead"
DIVERGED = "diverged"
UNLINKED = "unlinked"


@dataclass(frozen=True, slots=True)
class SyncState:
    state: str
    platform_ahead: bool
    git_ahead: bool
    conflict: bool
    head_version_id: UUID | None
    head_seq: int | None
    branch_sha: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "platformAhead": self.platform_ahead,
            "gitAhead": self.git_ahead,
            "conflict": self.conflict,
            "headSeq": self.head_seq,
            "branchSha": self.branch_sha,
        }


def derive_state(
    binding: Repository,
    head: HeadVersion | None,
    branch_sha: str | None,
    *,
    conflict: bool = False,
    held: bool = False,
) -> SyncState:
    """``branch_sha``: the watched branch's commit now (``None`` when it could not be read).

    ``held``: the last sync of the branch imported a change that waits for a person (it was read,
    so the cursor moved, but the platform does not hold it yet)."""
    exported = binding.last_exported_version_id
    imported = binding.last_imported_sha
    # A version that came *from* git (source_commit set) is not something to push back.
    unexported = head is not None and head.id != exported and not head.source_commit
    # Pushed to the sync branch but its PR is not merged yet: the default branch lacks it still.
    platform_ahead = unexported or binding.pending_baseline is not None
    known = {sha for sha in (imported, binding.last_exported_sha) if sha}
    git_ahead = held or (branch_sha is not None and bool(known) and branch_sha not in known)
    if exported is None and imported is None:
        state = UNLINKED
    elif conflict or (platform_ahead and git_ahead):
        state = DIVERGED
    elif platform_ahead:
        state = PLATFORM_AHEAD
    elif git_ahead:
        state = GIT_AHEAD
    else:
        state = IN_SYNC
    return SyncState(
        state=state,
        platform_ahead=platform_ahead,
        git_ahead=git_ahead,
        conflict=conflict,
        head_version_id=head.id if head is not None else None,
        head_seq=head.seq if head is not None else None,
        branch_sha=branch_sha,
    )


__all__ = ["DIVERGED", "GIT_AHEAD", "IN_SYNC", "PLATFORM_AHEAD", "UNLINKED", "SyncState", "derive_state"]

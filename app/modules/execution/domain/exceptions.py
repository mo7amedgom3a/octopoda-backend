"""Domain errors (framework-free). The application layer maps them to API errors."""

from app.modules.execution.domain.value_objects import WorkspaceStatus


class InvalidTransitionError(Exception):
    """A status change the workspace state machine does not allow."""

    def __init__(self, current: WorkspaceStatus, target: WorkspaceStatus) -> None:
        super().__init__(f"Cannot move a workspace from {current.value} to {target.value}")
        self.current = current
        self.target = target

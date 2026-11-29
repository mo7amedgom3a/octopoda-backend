"""Structural change-set failures (as opposed to rule violations, which are issues).

A ``PlanError`` means "these ops cannot be turned into a graph at all" — a duplicate temp id, a
target that is not part of the architecture, an unsupported pointer root. The application layer
turns one into a single blocking
:class:`~app.modules.warehouse.domain.value_objects.ValidationIssue`.
"""

from app.modules.warehouse.domain.change_set.codes import ERROR_INVALID_OP
from app.modules.warehouse.domain.value_objects import ValidationIssue
from app.shared.vocabulary import Severity


class PlanError(Exception):
    """A change set that cannot be planned; carries a stable code and an op-scoped path."""

    def __init__(self, message: str, *, code: str = ERROR_INVALID_OP, path: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.path = path

    def issue(self) -> ValidationIssue:
        return ValidationIssue(
            code=self.code,
            message=self.message,
            severity=Severity.HIGH,
            blocking=True,
            path=self.path,
        )

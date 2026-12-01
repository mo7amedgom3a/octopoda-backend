"""Application errors with stable ``OCTO_DSL_*`` codes."""

from app.core.errors import OctopodaError
from app.modules.dsl.application.policy import ERROR_TOO_LARGE


class DslTooLargeError(OctopodaError):
    """The text exceeds the size, declaration or nesting limit (parser abuse guard)."""

    status_code = 413
    code = ERROR_TOO_LARGE


__all__ = ["DslTooLargeError"]

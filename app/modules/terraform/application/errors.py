"""Application errors with stable ``OCTO_TF_*`` codes."""

from app.core.errors import OctopodaError
from app.modules.terraform.application.policy import ERROR_PLAN


class InvalidPlanError(OctopodaError):
    """The upload is not a Terraform plan (no ``format_version`` / no ``resource_changes``)."""

    status_code = 422
    code = ERROR_PLAN


__all__ = ["InvalidPlanError"]


class InvalidTargetError(OctopodaError):
    """The requested export target is not implemented yet (mermaid/octo)."""

    status_code = 422
    code = "OCTO_TF_422_TARGET"

"""Public contract of the audit module.

``AuditPort`` is the shared-kernel ``AuditTrail`` (``app.shared.audit``): agents and MCP append
``AuditEntry`` records (e.g. ``AuditAction.MCP_TOOL_CALL``) through ``get_audit_port`` /
``build_audit_port`` in ``app/api/deps.py``. Appends share the caller's transaction.
"""

from app.shared.audit import AuditAction, AuditEntry, AuditOutcome, AuditTrail

AuditPort = AuditTrail

__all__ = ["AuditAction", "AuditEntry", "AuditOutcome", "AuditPort"]

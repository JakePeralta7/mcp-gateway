"""Compatibility shim: the audit kernel now lives in :mod:`app.audit.record`.

Kept for one release so importers of ``app.proxy.audit`` keep working;
import from ``app.audit.record`` instead.
"""

from app.audit.record import (
    AuditContext,
    audit_request_context,
    bind_audit_identity,
    current_audit_context,
    details,
    hash_args,
    record_audit,
)

__all__ = [
    "AuditContext",
    "audit_request_context",
    "bind_audit_identity",
    "current_audit_context",
    "details",
    "hash_args",
    "record_audit",
]

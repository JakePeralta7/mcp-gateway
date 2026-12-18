"""Compatibility shim: the audit kernel now lives in :mod:`mcp_gateway.audit.record`.

Kept for one release so importers of ``mcp_gateway.proxy.audit`` keep working;
import from ``mcp_gateway.audit.record`` instead.
"""

from mcp_gateway.audit.record import (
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

"""Compatibility re-exports for the service-free audit source guard.

The implementation lives in ``scripts.architecture.audit`` so the same check
runs locally, in pytest, and in CI without Postgres, ClickHouse, or Docker.
"""

from __future__ import annotations

from scripts.architecture.audit import (
    AuditCall,
    AuditSourceGuard,
    call_name,
    load_audit_source_guard,
    recorded_operations,
)

__all__ = [
    "AuditCall",
    "AuditSourceGuard",
    "call_name",
    "load_audit_source_guard",
    "recorded_operations",
]

"""``audit`` resource."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..executor import OperationResult

__all__ = ["AuditResource"]


class AuditResource:
    """Typed wrappers for the read-only ``audit.*`` operations."""

    operation_ids: tuple[str, ...] = ("getAdminAudit", "getAdminAuditColumns")

    def __init__(self, execute: Callable[..., OperationResult]) -> None:
        self._execute = execute

    def list(self, **filters: Any) -> OperationResult:
        """Audit rows; filters mirror the query parameters (``getAdminAudit``)."""
        return self._execute("getAdminAudit", query=filters)

    def columns(self) -> OperationResult:
        """The columns available for ad-hoc audit queries (``getAdminAuditColumns``)."""
        return self._execute("getAdminAuditColumns")

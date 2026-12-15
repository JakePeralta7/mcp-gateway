"""Pydantic schemas for the admin audit-log API."""

from __future__ import annotations

from typing import Any, NotRequired, TypedDict

from pydantic import BaseModel, Field

_MAX_QUERY_LENGTH = 20_000


class SpoolPendingMeta(TypedDict):
    """Spool-pending visibility metadata (additive, T28b).

    Present only when the spool is non-empty or the writer is degraded;
    spooled rows themselves are not merged into reads (they appear after
    replay) — this only surfaces the invisibility window.
    """

    pending_events: int
    pending_bytes: int
    oldest_age_seconds: float


class AuditListResult(TypedDict):
    """Result of query_audit (total count, page rows, status tallies)."""

    total: int
    items: list[dict[str, Any]]
    status_counts: dict[str, int]
    spool_pending: NotRequired[SpoolPendingMeta]


class AuditQueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=_MAX_QUERY_LENGTH)

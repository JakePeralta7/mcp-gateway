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


class SpoolPendingMetaOut(BaseModel):
    """Pydantic mirror of `SpoolPendingMeta` for the OpenAPI response model."""

    pending_events: int
    pending_bytes: int
    oldest_age_seconds: float


class AuditEntryOut(BaseModel):
    """One normalized audit row, exactly as `query_audit` builds it.

    The frontend aliases this component (via `schema.d.ts`) instead of
    hand-declaring the row shape, so a field added here cannot drift from
    the list/workspace audit responses.
    """

    id: str
    ts: int
    workspace_id: int | None
    actor_type: str
    actor_id: str | None
    actor_name: str | None
    operation: str
    dataset: str
    category: str
    action: str
    status: str
    severity: str
    reason: str | None
    details: dict[str, Any] | None
    mcp_id: int | None
    mcp_name: str | None
    tool: str | None
    object_type: str
    object_id: str | None
    object_name: str | None
    duration_ms: int | None
    ip: str | None
    user_agent: str | None
    summary: str


class AuditListResultOut(BaseModel):
    """Result of `query_audit` (total count, page rows, status tallies)."""

    total: int
    items: list[AuditEntryOut]
    status_counts: dict[str, int]
    spool_pending: SpoolPendingMetaOut | None = None


class AuditColumnOut(BaseModel):
    """One entry of the audit query editor's column metadata."""

    name: str
    type: str
    description: str


class AuditColumnsOut(BaseModel):
    """Column metadata for the audit query editor."""

    columns: list[AuditColumnOut]


class AuditQueryResultOut(BaseModel):
    """Result of the ad-hoc audit SQL editor; rows match the list API."""

    success: bool
    rows: list[AuditEntryOut]
    count: int
    spool_pending: SpoolPendingMetaOut | None = None


class AuditQueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=_MAX_QUERY_LENGTH)

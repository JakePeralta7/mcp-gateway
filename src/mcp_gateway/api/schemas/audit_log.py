"""Pydantic schemas for the admin audit-log API."""

from __future__ import annotations

from typing import Any, TypedDict

from pydantic import BaseModel, Field

_MAX_QUERY_LENGTH = 20_000


class AuditListResult(TypedDict):
    """Result of query_audit (total count, page rows, status tallies)."""

    total: int
    items: list[dict[str, Any]]
    status_counts: dict[str, int]


class AuditQueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=_MAX_QUERY_LENGTH)

"""Typed result envelopes returned by the tool helpers.

Returning TypedDicts instead of ``dict[str, Any]`` lets the MCP SDK publish a
real outputSchema and validate structuredContent.
"""

from __future__ import annotations

from typing import Any, TypedDict

__all__ = ["ListResult", "list_result"]


class ListResult(TypedDict):
    """Uniform envelope for paginated list tools."""

    items: list[Any]
    total_count: int | None
    returned_count: int
    has_more: bool
    next_page: int | None
    request_id: str | None
    meta: dict[str, Any]


def list_result(
    items: list[Any],
    *,
    page: int,
    limit: int,
    total_count: int | None,
    has_more: bool,
    request_id: str | None,
    meta: dict[str, Any] | None = None,
) -> ListResult:
    """Trim the probe row and build the standard pagination envelope."""
    window = items[:limit]
    return {
        "items": window,
        "total_count": total_count,
        "returned_count": len(window),
        "has_more": has_more,
        "next_page": page + 1 if has_more else None,
        "request_id": request_id,
        "meta": dict(meta or {}),
    }

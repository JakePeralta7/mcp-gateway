"""Shared helpers for the domain modules: one call path, one result shape.

Every tool helper goes through :func:`call`, so the operation id is the only
thing a domain module chooses; path/query/body rendering, correlation IDs and
result serialization live here. :func:`paged` adds a uniform list envelope
(server-side limit/offset when the public operation supports it, a local slice
otherwise) and :func:`write` is the single write path with its read-only
pre-check.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel

from gateway_admin_mcp import runtime
from gateway_admin_mcp.results import ListResult, list_result

__all__ = [
    "DEFAULT_PAGE_SIZE",
    "SERVER_PAGING",
    "call",
    "deleted",
    "one",
    "paged",
    "to_json",
    "write",
]

DEFAULT_PAGE_SIZE = 50

#: Operations that accept server-side paging parameters. Everything else
#: returns its full list and is sliced locally.
SERVER_PAGING: dict[str, frozenset[str]] = {
    "getAdminAudit": frozenset({"limit", "offset"}),
    "getWorkspacesByWorkspaceIdAudit": frozenset({"limit", "offset"}),
    "getAdminMcpsByMcpIdEvents": frozenset({"limit"}),
}


def to_json(value: Any) -> Any:
    """Convert a client payload (pydantic models included) to plain JSON data."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Mapping):
        return {str(key): to_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_json(item) for item in value]
    return value


def _prune(values: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Drop unset query values; keep false/0/empty-string caller intent."""
    if not values:
        return None
    pruned = {key: value for key, value in values.items() if value is not None}
    return pruned or None


def call(
    operation_id: str,
    *,
    path_params: Mapping[str, Any] | None = None,
    query: Mapping[str, Any] | None = None,
    body: Any = None,
) -> Any:
    """Execute one allowlisted operation and return its raw result."""
    client = runtime.get_client()
    return client.execute(
        operation_id,
        path_params=dict(path_params) if path_params else None,
        query=_prune(query),
        body=body,
        request_id=runtime.get_correlation_id(),
    )


def _request_id(result: Any) -> str | None:
    request_id = getattr(result, "request_id", None)
    return request_id if isinstance(request_id, str) else None


def _status(result: Any) -> int:
    status = getattr(result, "status", 200)
    return status if isinstance(status, int) else 200


def one(
    operation_id: str,
    *,
    path_params: Mapping[str, Any] | None = None,
    query: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Fetch a single JSON object."""
    payload = to_json(call(operation_id, path_params=path_params, query=query).data)
    if not isinstance(payload, dict):
        raise ValueError(
            f"{operation_id} returned {type(payload).__name__}, expected a JSON object"
        )
    return payload


def _validate_page(page: int, limit: int) -> tuple[int, int]:
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise ValueError("page must be an integer >= 1")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be an integer >= 1")
    return page, min(limit, runtime.get_max_rows())


def _extract(payload: Any) -> tuple[list[Any], int | None, dict[str, Any]]:
    """Split a list payload into rows, an optional total and extra metadata."""
    if isinstance(payload, list):
        return payload, None, {}
    if isinstance(payload, dict):
        raw_total = payload.get("total")
        total = (
            raw_total if isinstance(raw_total, int) and not isinstance(raw_total, bool) else None
        )
        items = payload.get("items")
        if isinstance(items, list):
            meta = {key: value for key, value in payload.items() if key not in ("items", "total")}
            return items, total, meta
        list_keys = [key for key, value in payload.items() if isinstance(value, list)]
        if len(list_keys) == 1:
            key = list_keys[0]
            meta = {name: value for name, value in payload.items() if name != key}
            return payload[key], total, meta
        return [payload], total, {}
    return [payload], None, {}


def paged(
    operation_id: str,
    *,
    page: int = 1,
    limit: int = DEFAULT_PAGE_SIZE,
    path_params: Mapping[str, Any] | None = None,
    query: Mapping[str, Any] | None = None,
) -> ListResult:
    """Fetch one page and return the standard list envelope.

    When the operation supports ``limit``/``offset`` they are sent (with one
    probe row) and the response is sliced; otherwise the full list is fetched
    and the requested window is sliced locally. ``MCP_GATEWAY_MAX_ROWS`` caps
    the page size either way.
    """
    page, limit = _validate_page(page, limit)
    caps = SERVER_PAGING.get(operation_id, frozenset())
    offset = (page - 1) * limit
    params = dict(query or {})
    if "offset" in caps:
        params["offset"] = offset
    if "limit" in caps:
        params["limit"] = limit + 1 if "offset" in caps else offset + limit + 1

    result = call(operation_id, path_params=path_params, query=params)
    rows, total, meta = _extract(to_json(result.data))

    if "offset" in caps:
        window = rows[: limit + 1]
        has_more = len(window) > limit or (total is not None and offset + limit < total)
        total_count = total
    else:
        window = rows[offset : offset + limit + 1]
        has_more = len(window) > limit
        total_count = total if total is not None else len(rows)

    return list_result(
        window,
        page=page,
        limit=limit,
        total_count=total_count,
        has_more=has_more,
        request_id=_request_id(result),
        meta=meta,
    )


def _normalize_write_payload(payload: Any, *, result: Any) -> dict[str, Any]:
    if isinstance(payload, dict):
        return payload
    if isinstance(payload, list):
        return {"items": payload}
    return {"success": True, "status": _status(result), "request_id": _request_id(result)}


def write(
    operation_id: str,
    *,
    path_params: Mapping[str, Any] | None = None,
    body: Any = None,
) -> dict[str, Any]:
    """Perform one mutation; fails closed before the client in read-only mode."""
    runtime.ensure_writes_allowed()
    result = call(operation_id, path_params=path_params, body=body)
    return _normalize_write_payload(to_json(result.data), result=result)


def deleted(
    operation_id: str,
    *,
    path_params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Perform one delete and return the standard deletion envelope."""
    runtime.ensure_writes_allowed()
    result = call(operation_id, path_params=path_params)
    payload = to_json(result.data)
    if isinstance(payload, dict) and payload:
        return payload
    return {"deleted": True, "status": _status(result), "request_id": _request_id(result)}

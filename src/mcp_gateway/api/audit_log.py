"""Admin API: audit log viewer — reads from ClickHouse."""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from mcp_gateway.api.schemas.audit_log import (
    AuditColumnsOut,
    AuditEntryOut,
    AuditListResult,
    AuditListResultOut,
    AuditQueryRequest,
    AuditQueryResultOut,
    SpoolPendingMeta,
    SpoolPendingMetaOut,
)
from mcp_gateway.audit.clickhouse import AuditStoreUnavailable, get_writer
from mcp_gateway.audit.clickhouse_schema import column_metadata
from mcp_gateway.audit.schema import parse_details, summarize_audit_row
from mcp_gateway.auth.dependencies import require_admin

router = APIRouter(
    prefix="/api/admin/audit", tags=["admin-audit"], dependencies=[Depends(require_admin)]
)

logger = logging.getLogger(__name__)


def _spool_pending_meta(writer: Any) -> SpoolPendingMeta | None:
    """Spool-pending metadata for a successful audit response, or None when clean.

    Duck-typed so fake writers in tests need only a ``spool_pending_meta``
    (real writer) or a ``_spool`` with ``pending_snapshot()``. Metadata
    failures never fail the read itself. Spooled rows are not merged into
    the results (documented bound); this only surfaces the window.
    """
    try:
        meta_fn = getattr(writer, "spool_pending_meta", None)
        if callable(meta_fn):
            meta = meta_fn()
            if not isinstance(meta, dict):
                return None
            return SpoolPendingMeta(
                pending_events=int(meta.get("pending_events", 0)),
                pending_bytes=int(meta.get("pending_bytes", 0)),
                oldest_age_seconds=float(meta.get("oldest_age_seconds", 0.0)),
            )
        spool = getattr(writer, "_spool", None)
        snapshot_fn = getattr(spool, "pending_snapshot", None)
        if not callable(snapshot_fn):
            return None
        snapshot = snapshot_fn()
        readiness_fn = getattr(writer, "audit_readiness", None)
        degraded = callable(readiness_fn) and readiness_fn() != "ok"
        if snapshot.pending_events <= 0 and not degraded:
            return None
        return {
            "pending_events": snapshot.pending_events,
            "pending_bytes": snapshot.pending_bytes,
            "oldest_age_seconds": snapshot.oldest_age_seconds,
        }
    except Exception:  # noqa: BLE001 - metadata must never fail a read
        logger.debug("audit_spool_pending_meta_failed", exc_info=True)
        return None


def _epoch_seconds(value: Any) -> int:
    """Coerce a driver/JSON timestamp value to epoch seconds.

    Datetimes are UTC-attached when naive (clickhouse-connect returns
    DateTime64 naive even though the column is UTC), millisecond numbers use
    the frontend's historical >1e12 heuristic, numeric and ISO strings are
    parsed, and anything else becomes 0.
    """
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return int(value.timestamp())
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            return 0
        return int(value / 1000) if value > 1e12 else int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0
        try:
            return _epoch_seconds(float(text))
        except ValueError:
            pass
        try:
            return _epoch_seconds(datetime.fromisoformat(text.replace("Z", "+00:00")))
        except ValueError:
            return 0
    return 0


def _int_or_none(value: Any) -> int | None:
    """Tolerant integer coercion: None for empty/non-numeric, floats truncate."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return int(value)
    try:
        number = float(value)
    except TypeError, ValueError:
        return None
    if not math.isfinite(number):
        return None
    return int(number)


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _text_or_none(value: Any) -> str | None:
    return None if value is None else str(value)


def _text_or_default(value: Any, default: str) -> str:
    return default if value is None else str(value)


def audit_row_out(raw: Mapping[str, Any], *, fallback_id: str = "") -> dict[str, Any]:
    """Shape one raw audit row into the `AuditEntryOut` contract.

    Shared by the filtered list and the ad-hoc SQL editor so both surfaces
    agree field for field. Tolerant coercions only fire where the raw driver
    value would otherwise be invalid for the model (numeric strings,
    millisecond timestamps, JSON-string details); well-typed rows pass
    through unchanged.
    """
    row: dict[str, Any] = {
        "id": str(raw.get("id") or fallback_id),
        "ts": _epoch_seconds(raw.get("ts")),
        "workspace_id": _int_or_none(raw.get("workspace_id")),
        "actor_type": _text(raw.get("actor_type")),
        "actor_id": _text_or_none(raw.get("actor_id")),
        "actor_name": _text_or_none(raw.get("actor_name")),
        "operation": _text(raw.get("operation")),
        "dataset": _text(raw.get("dataset")),
        "category": _text(raw.get("category")),
        "action": _text(raw.get("action")),
        "status": _text_or_default(raw.get("status"), "ok"),
        "severity": _text_or_default(raw.get("severity"), "info"),
        "reason": _text_or_none(raw.get("reason")),
        "details": parse_details(raw.get("details")),
        "mcp_id": _int_or_none(raw.get("mcp_id")),
        "mcp_name": _text_or_none(raw.get("mcp_name")),
        "tool": _text_or_none(raw.get("tool")),
        "object_type": _text(raw.get("object_type")),
        "object_id": _text_or_none(raw.get("object_id")),
        "object_name": _text_or_none(raw.get("object_name")),
        "duration_ms": _int_or_none(raw.get("duration_ms")),
        "ip": _text_or_none(raw.get("ip")),
        "user_agent": _text_or_none(raw.get("user_agent")),
    }
    row["summary"] = summarize_audit_row(row)
    return row


async def query_audit(
    workspace_id: int | None = None,
    actor_type: str | None = None,
    actor_id: str | None = None,
    operation: str | None = None,
    status: str | None = None,
    severity: str | None = None,
    dataset: str | None = None,
    category: str | None = None,
    action: str | None = None,
    mcp_id: int | None = None,
    tool: str | None = None,
    ts_from: int | None = None,
    ts_to: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> AuditListResult:
    """Run a filtered audit query. Shared by the admin and user-scoped endpoints."""
    writer = get_writer()
    if writer is None:
        raise HTTPException(status_code=503, detail="audit store unavailable")

    conditions: list[str] = []
    params: dict[str, Any] = {}

    if workspace_id is not None:
        conditions.append("workspace_id = {workspace_id:Int64}")
        params["workspace_id"] = workspace_id
    if actor_type:
        conditions.append("actor_type = {actor_type:String}")
        params["actor_type"] = actor_type
    if actor_id:
        conditions.append("actor_id = {actor_id:String}")
        params["actor_id"] = actor_id
    if operation:
        conditions.append("operation = {operation:String}")
        params["operation"] = operation
    if status:
        conditions.append("status = {status:String}")
        params["status"] = status
    if severity:
        conditions.append("severity = {severity:String}")
        params["severity"] = severity
    if dataset:
        conditions.append("dataset = {dataset:String}")
        params["dataset"] = dataset
    if category:
        conditions.append("category = {category:String}")
        params["category"] = category
    if action:
        conditions.append("action = {action:String}")
        params["action"] = action
    if mcp_id is not None:
        conditions.append("mcp_id = {mcp_id:Int64}")
        params["mcp_id"] = mcp_id
    if tool:
        conditions.append("tool = {tool:String}")
        params["tool"] = tool
    if ts_from is not None:
        conditions.append("ts >= {ts_from:DateTime64(3)}")
        params["ts_from"] = datetime.fromtimestamp(ts_from, tz=UTC)
    if ts_to is not None:
        conditions.append("ts <= {ts_to:DateTime64(3)}")
        params["ts_to"] = datetime.fromtimestamp(ts_to, tz=UTC)

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    count_sql = f"SELECT count() FROM audit_logs {where}"
    status_sql = f"SELECT status, count() AS count FROM audit_logs {where} GROUP BY status"
    rows_sql = (
        f"SELECT id, ts, workspace_id, actor_type, actor_id, actor_name, operation, "
        f"dataset, category, action, status, severity, reason, details, "
        f"mcp_id, mcp_name, tool, object_type, object_id, object_name, "
        f"duration_ms, ip, user_agent "
        f"FROM audit_logs {where} "
        f"ORDER BY ts DESC, id DESC "
        f"LIMIT {{limit:UInt32}} OFFSET {{offset:UInt32}}"
    )
    params["limit"] = limit
    params["offset"] = offset

    query_params = {k: v for k, v in params.items() if k not in ("limit", "offset")}

    try:
        total_rows = await writer.query(count_sql, query_params)
        status_rows = await writer.query(status_sql, query_params)
        rows = await writer.query(rows_sql, params)
    except Exception as exc:
        # Writer degraded or the query timed out (ClickHouse down/slow).
        logger.exception("audit query failed")
        raise HTTPException(status_code=503, detail="audit store unavailable") from exc
    total = int(total_rows[0].get("count()", 0)) if total_rows else 0
    status_counts = {str(r.get("status") or "unknown"): int(r.get("count", 0)) for r in status_rows}

    items = [audit_row_out(r) for r in rows]

    result: AuditListResult = {
        "total": total,
        "items": items,
        "status_counts": status_counts,
    }
    spool_pending = _spool_pending_meta(writer)
    if spool_pending is not None:
        result["spool_pending"] = spool_pending
    return result


@router.get("", response_model=AuditListResultOut)
async def list_audit(
    workspace_id: int | None = Query(default=None, ge=1),
    actor_type: str | None = None,
    actor_id: str | None = None,
    operation: str | None = None,
    status: str | None = None,
    severity: str | None = None,
    dataset: str | None = None,
    category: str | None = None,
    action: str | None = None,
    mcp_id: int | None = Query(default=None, ge=1),
    tool: str | None = None,
    ts_from: int | None = Query(default=None, ge=0, le=4102444800),
    ts_to: int | None = Query(default=None, ge=0, le=4102444800),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    result = await query_audit(
        workspace_id=workspace_id,
        actor_type=actor_type,
        actor_id=actor_id,
        operation=operation,
        status=status,
        severity=severity,
        dataset=dataset,
        category=category,
        action=action,
        mcp_id=mcp_id,
        tool=tool,
        ts_from=ts_from,
        ts_to=ts_to,
        limit=limit,
        offset=offset,
    )
    return dict(result)


# ---------------------------------------------------------------------------
# Query API v2: read-only SQL over the audit_logs table
# ---------------------------------------------------------------------------

_MAX_QUERY_ROWS = 1000
_IDENT = r"(?:[A-Za-z_][\w]*|\"[^\"]*\"|`[^`]*`)"
_TABLE_REF = re.compile(rf"\b(?:from|join)\s+({_IDENT}(?:\s*\.\s*{_IDENT})*)", re.IGNORECASE)
# Only single-quoted strings are literals. Double quotes and backticks delimit
# identifiers in ClickHouse; blanking them hid qualified table references from
# the checks below.
# Any $...$ pair on one line outside a literal/identifier counts as a heredoc
# opener. The accepted tag charset is not enumerated on purpose: current
# ClickHouse accepts only [A-Za-z0-9_] tags (verified: $a-b$/$a.b$ are syntax
# errors server-side), but guessing the server's charset lets a future or
# exotic tag hide a quote again. A stray $ pair has no valid use in viewer
# SELECTs ({name:Type} parameters and single-quoted literals are unaffected,
# as the scan reaches $ only outside those), so rejecting is the safe side.
_HEREDOC_OPENER = re.compile(r"\$[^$\n]*\$")
_LIMIT = re.compile(r"\b(?:limit\s+\d+|offset\s+\d+)", re.IGNORECASE)
_FORBIDDEN_CLAUSES = re.compile(
    r"\b(?:into\s+(?:outfile|dumpfile)|format|settings)\b", re.IGNORECASE
)
_FORBIDDEN_FUNCTIONS = re.compile(
    r"\b(?:file|url|remote|remoteSecure|s3|s3Cluster|jdbc|odbc|hdfs|mysql|"
    r"postgresql|sqlite|input|azureBlobStorage|deltaLake|iceberg|hudi|gcs|"
    r"redis|mongodb)\s*\(",
    re.IGNORECASE,
)


def _without_string_literals(query: str) -> str:
    """Blank out single-quoted literals so keyword checks never fire on data.

    The scan tokenizes the way ClickHouse lexes these forms (verified against
    a server): inside a single-quoted string a backslash escapes the next
    character and ``''`` is an escaped quote, so neither ends the literal a
    scan might wrongly treat as code (or vice versa). Double/backtick-quoted
    identifiers are copied verbatim (backslash-aware) so table and function
    checks still see them, and a delimiter inside one cannot be mistaken for
    a string opener.

    Dollar-quoted heredocs (``$$...$$`` / ``$tag$...$tag$``, any tag) are
    rejected outright wherever one opens outside a literal/identifier: a
    quote inside a heredoc would otherwise let the scan blank out a real
    ``FROM system.users`` (or ``url(...)``) that ClickHouse executes.
    Heredoc markers inside a single-quoted literal are data, not syntax.

    This is only a guard helper, not a SQL parser: the query is still
    restricted to a single SELECT over one unqualified table and executed
    as the gateway's least-privilege ClickHouse identity (see the
    operations docs).
    """
    out: list[str] = []
    index = 0
    length = len(query)
    while index < length:
        char = query[index]
        if char == "'":
            index += 1
            while index < length:
                current = query[index]
                if current == "\\":
                    index += 2
                    continue
                if current == "'":
                    if index + 1 < length and query[index + 1] == "'":
                        index += 2
                        continue
                    index += 1
                    break
                index += 1
            out.append("''")
            continue
        if char in {'"', "`"}:
            start = index
            index += 1
            while index < length:
                current = query[index]
                if current == "\\":
                    index += 2
                    continue
                index += 1
                if current == char:
                    break
            out.append(query[start:index])
            continue
        if char == "$" and _HEREDOC_OPENER.match(query, index):
            raise HTTPException(
                status_code=400,
                detail=(
                    "dollar-quoted string literals (heredocs) are not allowed; "
                    "use single-quoted strings"
                ),
            )
        out.append(char)
        index += 1
    return "".join(out)


def _validated_query(raw: str) -> str:
    """Constrain ad-hoc SQL to a bounded, single read-only SELECT over audit_logs.

    The editor is admin-only, but the audit table lives in a shared ClickHouse
    instance. Every row cap is imposed by the gateway: a caller cannot raise it
    with its own LIMIT, hide one inside a string literal, or qualify a table name
    to read another database's ``audit_logs``.
    """
    query = raw.strip()
    if query.endswith(";"):
        query = query[:-1].rstrip()
    if not query:
        raise HTTPException(status_code=400, detail="query is empty")
    if ";" in query:
        raise HTTPException(status_code=400, detail="only a single statement is allowed")
    if not re.match(r"(?is)^(?:select|with)\b", query):
        raise HTTPException(status_code=400, detail="only SELECT queries are allowed")

    scan = _without_string_literals(query)
    if any(marker in scan for marker in ("--", "/*", "#", "//")):
        raise HTTPException(status_code=400, detail="SQL comments are not allowed")
    if _FORBIDDEN_CLAUSES.search(scan):
        raise HTTPException(status_code=400, detail="query contains a forbidden clause")
    # Double quotes/backticks delimit identifiers in ClickHouse, so a quoted
    # function name (e.g. "url"(...)) is still a forbidden function call.
    function_scan = scan.replace('"', "").replace("`", "")
    if _FORBIDDEN_FUNCTIONS.search(function_scan):
        raise HTTPException(status_code=400, detail="query uses a forbidden function")
    if _LIMIT.search(scan):
        raise HTTPException(
            status_code=400,
            detail="LIMIT/OFFSET is set by the gateway; remove it from the query",
        )
    for ref in _TABLE_REF.findall(scan):
        parts = [part.strip().strip('`"') for part in ref.split(".")]
        if len(parts) != 1 or parts[0].lower() != "audit_logs":
            raise HTTPException(
                status_code=400,
                detail="queries may only read the unqualified audit_logs table",
            )
    # Outer cap is always authoritative; the inner query supplies rows only.
    return f"SELECT * FROM ({query}) LIMIT {_MAX_QUERY_ROWS}"


@router.get("/columns", response_model=AuditColumnsOut)
async def audit_columns() -> dict[str, Any]:
    """Column metadata for the audit query editor."""
    return {"columns": column_metadata()}


@router.post("/query", response_model=AuditQueryResultOut)
async def run_audit_query(body: AuditQueryRequest) -> AuditQueryResultOut:
    """Run a validated read-only query and return normalized audit rows."""
    writer = get_writer()
    if writer is None:
        raise HTTPException(status_code=503, detail="audit store unavailable")
    sql = _validated_query(body.query)
    try:
        rows = await writer.query(sql)
    except AuditStoreUnavailable as exc:
        raise HTTPException(status_code=503, detail="audit store unavailable") from exc
    except Exception as exc:
        # The SQL has already passed validation, so a driver error means the
        # audit store is down, slow, or missing — not a caller mistake.
        logger.warning("audit_query_failed", exc_info=True)
        raise HTTPException(status_code=503, detail="audit query unavailable") from exc

    # Same shaper as the filtered list: custom SQL gets structured details,
    # defaults for omitted columns and the backend-computed summary.
    shaped_rows = [audit_row_out(row, fallback_id=f"row-{index}") for index, row in enumerate(rows)]
    spool_pending = _spool_pending_meta(writer)
    return AuditQueryResultOut(
        success=True,
        rows=[AuditEntryOut(**row) for row in shaped_rows],
        count=len(shaped_rows),
        spool_pending=(SpoolPendingMetaOut(**spool_pending) if spool_pending is not None else None),
    )

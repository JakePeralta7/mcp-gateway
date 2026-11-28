"""Admin API: audit log viewer — reads from ClickHouse."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from mcp_gateway.audit.clickhouse import AuditStoreUnavailable, column_metadata, get_writer
from mcp_gateway.auth.dependencies import require_admin

router = APIRouter(
    prefix="/api/admin/audit", tags=["admin-audit"], dependencies=[Depends(require_admin)]
)

logger = logging.getLogger(__name__)


def _summarize(row: dict[str, Any]) -> str:
    """Human-readable summary for an audit row dict.

    Sourced from the typed columns and the ``details`` payload so every
    operation (admin actions, tool calls, login attempts, cache flushes) reads
    as a sentence rather than a snake-case code.
    """
    op = row.get("operation", "")
    det: dict[str, Any] = row.get("details") or {}
    actor = row.get("actor_type", "")
    actor_name = row.get("actor_name") or det.get("actor_name")
    if isinstance(actor_name, str) and actor_name:
        actor = actor_name
    elif actor == "system":
        actor = "system"

    if op in ("tool_call", "tool_call_denied", "tool_call_unavailable"):
        mcp = row.get("mcp_name") or det.get("mcp_name") or ""
        tool = row.get("tool") or det.get("tool") or ""
        target = (f"{mcp} / {tool}" if mcp or tool else "tool").strip(" /")
        if op == "tool_call":
            latency = row.get("duration_ms")
            if latency is None:
                latency = det.get("duration_ms")
            cached = det.get("cached")
            ms = f" ({latency} ms)" if isinstance(latency, int) else ""
            cache_note = " (cached)" if cached else ""
            return f"{actor} called {target}{ms}{cache_note}"
        why = f" — {row.get('reason')}" if row.get("reason") else ""
        verb = "was denied" if op == "tool_call_denied" else "could not reach"
        return f"{actor} {verb} {target}{why}"

    if op.startswith("mcp_"):
        verb = op[len("mcp_"):].replace("_", " ")
        mcp_name = row.get("mcp_name") or det.get("mcp_name") or ""
        subject = mcp_name or "MCP"
        return f"{actor}: MCP {subject} — {verb}"

    if op.startswith("catalog_entry_"):
        verb = op[len("catalog_entry_"):].replace("_", " ")
        key = det.get("catalog_key") or row.get("object_name") or "entry"
        name = det.get("name")
        subject = f"{name} ({key})" if name else key
        return f"{actor}: catalog entry {subject} — {verb}"

    if op == "tool_approval_requested":
        tool = row.get("tool") or det.get("tool") or "tool"
        mcp = row.get("mcp_name") or det.get("mcp_name")
        target = f"{mcp} / {tool}" if mcp else tool
        return f"{actor} requested approval for {target}"

    if op in (
        "admin_login",
        "admin_login_failed",
        "admin_logout",
        "admin_bootstrapped",
        "user_login",
        "user_login_failed",
        "user_logout",
    ):
        # ``username`` is promoted to ``object_name``; older rows kept it in
        # details, so fall back to that.
        username = row.get("object_name") or det.get("username")
        if op in ("admin_login_failed", "user_login_failed"):
            return f"{actor}: failed login for {username!r}"
        if op in ("admin_login", "user_login"):
            return f"{actor}: {username} logged in"
        if op in ("admin_logout", "user_logout"):
            return f"{actor} logged out"
        if op == "admin_bootstrapped":
            return f"{actor}: bootstrap complete — created admin {username}"

    if op.startswith("agent_"):
        verb = op[len("agent_"):].replace("_", " ")
        agent = det.get("agent_name") or row.get("object_name")
        subject = f"agent {agent}" if agent else "agent"
        return f"{actor}: {subject} — {verb}"

    if op.startswith("group_"):
        verb = op[len("group_"):].replace("_", " ")
        group = det.get("group_name") or row.get("object_name")
        subject = f"group {group}" if group else "group"
        return f"{actor}: {subject} — {verb}"

    if op in ("user_updated", "user_deleted"):
        username = row.get("object_name") or det.get("username")
        verb = "updated" if op == "user_updated" else "deleted"
        subject = f"user {username}" if username else "user"
        return f"{actor}: {subject} — {verb}"

    if op.startswith("trusted_ca_"):
        verb = "created" if op == "trusted_ca_created" else "deleted"
        name = det.get("ca_name") or row.get("object_name")
        subject = f"trusted CA {name}" if name else "trusted CA"
        return f"{actor}: {subject} — {verb}"

    if op.startswith("policy_"):
        verb = op[len("policy_"):].replace("_", " ")
        policy = det.get("policy_name") or row.get("object_name")
        subject = f"policy {policy}" if policy else "policy"
        return f"{actor}: {subject} — {verb}"

    if op.startswith("workspace_"):
        verb = op[len("workspace_"):].replace("_", " ")
        workspace = det.get("workspace_name") or row.get("object_name")
        subject = f"workspace {workspace}" if workspace else "workspace"
        return f"{actor}: {subject} — {verb}"

    if op.startswith("role_"):
        verb = op[len("role_"):].replace("_", " ")
        role = det.get("role_name")
        subject = f"role {role}" if role else "role"
        return f"{actor}: {subject} — {verb}"

    if op == "setting_updated":
        key = det.get("setting_key") or row.get("object_name")
        return f"{actor}: updated setting {key}" if key else f"{actor}: updated a setting"

    if op == "cache_flushed":
        cleared = det.get("cache_entries")
        n = f" ({cleared} entries)" if isinstance(cleared, int) else ""
        return f"{actor} flushed the tool cache{n}"

    pretty = op.replace("_", " ")
    return f"{actor}: {pretty}"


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
) -> dict:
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
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    total = int(total_rows[0].get("count()", 0)) if total_rows else 0
    status_counts = {
        str(r.get("status") or "unknown"): int(r.get("count", 0)) for r in status_rows
    }

    items = []
    for r in rows:
        raw_details = r.get("details") or "{}"
        det: dict[str, Any] = {}
        if isinstance(raw_details, str):
            try:
                det = json.loads(raw_details)
            except json.JSONDecodeError:
                pass
        elif isinstance(raw_details, dict):
            det = raw_details

        ts_val = r.get("ts")
        if isinstance(ts_val, datetime):
            # clickhouse-connect returns DateTime64 as a naive datetime even
            # though the column is defined UTC. Attach the timezone so
            # .timestamp() doesn't misinterpret it as local time.
            if ts_val.tzinfo is None:
                ts_val = ts_val.replace(tzinfo=UTC)
            ts_int = int(ts_val.timestamp())
        else:
            ts_int = int(ts_val or 0)

        row_dict: dict[str, Any] = {
            "id": str(r.get("id", "")),
            "ts": ts_int,
            "workspace_id": r.get("workspace_id"),
            "actor_type": r.get("actor_type", ""),
            "actor_id": r.get("actor_id"),
            "actor_name": r.get("actor_name"),
            "operation": r.get("operation", ""),
            "dataset": r.get("dataset", ""),
            "category": r.get("category", ""),
            "action": r.get("action", ""),
            "status": r.get("status", "ok"),
            "severity": r.get("severity", "info"),
            "reason": r.get("reason"),
            "details": det,
            "mcp_id": r.get("mcp_id"),
            "mcp_name": r.get("mcp_name"),
            "tool": r.get("tool"),
            "object_type": r.get("object_type", ""),
            "object_id": r.get("object_id"),
            "object_name": r.get("object_name"),
            "duration_ms": r.get("duration_ms"),
            "ip": r.get("ip"),
            "user_agent": r.get("user_agent"),
        }
        row_dict["summary"] = _summarize(row_dict)
        items.append(row_dict)

    return {"total": total, "items": items, "status_counts": status_counts}


@router.get("")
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
) -> dict:
    return await query_audit(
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


# ---------------------------------------------------------------------------
# Query API v2: read-only SQL over the audit_logs table
# ---------------------------------------------------------------------------

_MAX_QUERY_LENGTH = 20_000
_MAX_QUERY_ROWS = 1000
_IDENT = r"(?:[A-Za-z_][\w]*|\"[^\"]*\"|`[^`]*`)"
_TABLE_REF = re.compile(
    rf"\b(?:from|join)\s+({_IDENT}(?:\s*\.\s*{_IDENT})*)", re.IGNORECASE
)
# Only single-quoted strings are literals. Double quotes and backticks delimit
# identifiers in ClickHouse; blanking them hid qualified table references from
# the checks below.
_STRING_LITERAL = re.compile(r"'(?:''|[^'])*'")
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


class AuditQueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=_MAX_QUERY_LENGTH)


def _without_string_literals(query: str) -> str:
    """Blank out single-quoted literals so keyword checks never fire on data.

    Double-quoted and backtick-quoted identifiers stay visible so table and
    function checks can inspect them. This is only a guard helper, not a SQL
    parser: the query is still restricted to a single SELECT over one
    unqualified table and executed with a read-only ClickHouse role (see the
    operations docs).
    """
    return _STRING_LITERAL.sub("''", query)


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
        parts = [part.strip().strip("`\"") for part in ref.split(".")]
        if len(parts) != 1 or parts[0].lower() != "audit_logs":
            raise HTTPException(
                status_code=400,
                detail="queries may only read the unqualified audit_logs table",
            )
    # Outer cap is always authoritative; the inner query supplies rows only.
    return f"SELECT * FROM ({query}) LIMIT {_MAX_QUERY_ROWS}"


@router.get("/columns")
async def audit_columns() -> dict:
    """Column metadata for the audit query editor."""
    return {"columns": column_metadata()}


@router.post("/query")
async def run_audit_query(body: AuditQueryRequest) -> dict:
    """Run a validated read-only query and return rows as dicts."""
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

    # Parse details column (stored as JSON string in ClickHouse) for consistency
    # with the list API, so custom queries also get structured payloads.
    normalized_rows = []
    for r in rows:
        row_copy = dict(r)
        raw_details = r.get("details") or "{}"
        det: dict[str, Any] = {}
        if isinstance(raw_details, str):
            try:
                det = json.loads(raw_details)
            except json.JSONDecodeError:
                pass
        elif isinstance(raw_details, dict):
            det = raw_details
        row_copy["details"] = det
        normalized_rows.append(row_copy)
    
    return {"success": True, "rows": normalized_rows, "count": len(normalized_rows)}

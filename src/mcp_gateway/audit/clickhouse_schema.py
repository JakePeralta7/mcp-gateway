"""ClickHouse schema ownership for the audit writer.

Owns the ``audit_logs`` table DDL, the expected column registry, column
drift detection and TTL reconciliation. ``ClickHouseAuditWriter`` keeps the
client lifecycle and readiness state; this unit is pure schema logic that
tests can drive against a fake client without a writer.
"""

from __future__ import annotations

import asyncio
import logging
import re

from clickhouse_connect.driver.asyncclient import AsyncClient

from mcp_gateway.metrics import set_audit_schema_drift_issues

_logger = logging.getLogger(__name__)

_TABLE = "audit_logs"

# Column name -> DDL fragment. The same mapping drives CREATE (fresh installs)
# and ALTER ... ADD COLUMN (upgrades), so the two can never drift.
_COLUMN_DDL: dict[str, str] = {
    "id": "UUID DEFAULT generateUUIDv4()",
    "ts": "DateTime64(3, 'UTC') DEFAULT now64(3)",
    "workspace_id": "Nullable(Int64)",
    "actor_type": "LowCardinality(String)",
    "actor_id": "Nullable(String)",
    "actor_name": "Nullable(String)",
    "trace_id": "Nullable(String)",
    "mcp_session_id": "Nullable(String)",
    "operation": "LowCardinality(String)",
    "dataset": "LowCardinality(String) DEFAULT ''",
    "category": "LowCardinality(String) DEFAULT ''",
    "action": "LowCardinality(String) DEFAULT ''",
    "status": "LowCardinality(String) DEFAULT 'ok'",
    "severity": "LowCardinality(String) DEFAULT 'info'",
    "reason": "Nullable(String)",
    "details": "String DEFAULT '{}'",
    "mcp_id": "Nullable(Int64)",
    "mcp_name": "Nullable(String)",
    "tool": "Nullable(String)",
    "object_type": "LowCardinality(String) DEFAULT ''",
    "object_id": "Nullable(String)",
    "object_name": "Nullable(String)",
    "duration_ms": "Nullable(Int32)",
    "ip": "Nullable(String)",
    "user_agent": "Nullable(String)",
}

_COLUMNS = list(_COLUMN_DDL)

# Human-readable description per column, surfaced by the audit query editor.
_COLUMN_DESCRIPTIONS: dict[str, str] = {
    "id": "Unique event id (UUID).",
    "ts": "Event timestamp (UTC).",
    "workspace_id": "Workspace the event belongs to.",
    "actor_type": "Who acted: agent, admin, system or approver.",
    "actor_id": "Stable identifier of the actor.",
    "actor_name": "Display name of the actor at event time.",
    "trace_id": "Request trace id for correlating spans and logs.",
    "mcp_session_id": "MCP transport session id, when applicable.",
    "operation": "Raw operation name (e.g. tool_call).",
    "dataset": "Logical dataset the event belongs to.",
    "category": "Envelope category (tool, iam, configuration, …).",
    "action": "Envelope action (call, create, update, deny, …).",
    "status": "Outcome: ok, error, denied or unavailable.",
    "severity": "Severity: info, warning or error.",
    "reason": "Short machine-readable reason for denials/errors.",
    "details": "Dataset-specific JSON payload.",
    "mcp_id": "MCP definition id, for MCP/tool events.",
    "mcp_name": "MCP name at event time.",
    "tool": "Tool name, for tool events.",
    "object_type": "Type of the affected object.",
    "object_id": "Stable id of the affected object.",
    "object_name": "Display name of the affected object.",
    "duration_ms": "Operation duration in milliseconds.",
    "ip": "Client IP address.",
    "user_agent": "Client user agent.",
}


def _ttl_ddl(retention_days: int) -> str | None:
    """ALTER-TABLE statement for audit retention, or None when retention is off.

    ``retention_days <= 0`` means "retain forever" (the deliberate
    operator opt-out; the default is 90 days): no TTL is applied.
    Re-applying the same TTL is idempotent in ClickHouse,
    so schema-ensure can run this on every startup/recovery. Returning the
    knob to 0 deliberately does NOT remove an existing TTL — see
    ``ClickHouseSchema.ensure``.
    """
    days = int(retention_days)
    if days <= 0:
        return None
    return f"ALTER TABLE {_TABLE} MODIFY TTL ts + INTERVAL {days} DAY"


def _column_type(ddl: str) -> str:
    """Strip a DDL default expression, leaving the ClickHouse type."""
    return re.sub(r"\s+DEFAULT\s+.*$", "", ddl, flags=re.IGNORECASE)


def _normalize_type(type_name: str) -> str:
    """Canonical type string for drift comparison.

    Whitespace-insensitive (ClickHouse renders ``DateTime64(3, 'UTC')`` with
    a space after the comma), and the DateTime64 timezone parameter is
    dropped: ``DateTime64(3)`` and ``DateTime64(3, 'UTC')`` store identically,
    so a rendering difference there must not read as drift.
    """
    text = re.sub(r"\s+", "", str(type_name))
    return re.sub(r",'(?:UTC|utc)'", "", text)


def column_metadata() -> list[dict[str, str]]:
    """Column name/type/description list for the audit query editor."""
    return [
        {
            "name": name,
            "type": _column_type(ddl),
            "description": _COLUMN_DESCRIPTIONS.get(name, ""),
        }
        for name, ddl in _COLUMN_DDL.items()
    ]


_DDL = (
    "CREATE TABLE IF NOT EXISTS audit_logs\n(\n    "
    + ",\n    ".join(f"{name:<12} {ddl}" for name, ddl in _COLUMN_DDL.items())
    + "\n) ENGINE = MergeTree\n"
    "PARTITION BY toYYYYMM(ts)\n"
    "ORDER BY (ts, actor_type, operation)\n"
    "SETTINGS index_granularity = 8192\n"
)


class ClickHouseSchema:
    """Owns the audit_logs DDL, column drift and retention TTL.

    ``drift`` holds the issues from the last ensure and ``blocking`` is True
    only for type mismatches, which gate writes to the spool; missing columns
    are auto-added and extra columns are harmless to explicit-column inserts.
    """

    def __init__(
        self,
        *,
        op_timeout: float = 5.0,
        logger: logging.Logger | None = None,
    ) -> None:
        self.drift: list[str] = []
        self.blocking = False
        self._op_timeout = float(op_timeout)
        self._logger = logger or _logger

    async def ensure(self, client: AsyncClient, *, database: str, retention_days: int) -> list[str]:
        """Create the table, reconcile columns, apply retention; return drift.

        Raises on ClickHouse failure: the caller owns readiness state, the
        failure log and client invalidation. Type mismatches do not raise -
        the table exists and reads keep working - but they set ``blocking``
        so writes spool until an operator fixes the column type.
        """
        self.drift = []
        self.blocking = False
        await asyncio.wait_for(client.command(_DDL), timeout=self._op_timeout)
        issues = await asyncio.wait_for(
            self._ensure_columns(client, database), timeout=self._op_timeout
        )
        self.drift = issues
        self.blocking = any(issue.startswith("type_mismatch:") for issue in issues)
        set_audit_schema_drift_issues(len(issues))
        if issues:
            log = self._logger.error if self.blocking else self._logger.warning
            log(
                "clickhouse_audit_schema_drift",
                extra={
                    "issues": issues,
                    "hint": (
                        "audit_logs differs from the expected schema; type "
                        "mismatches spool writes (no auto-MODIFY — narrowing "
                        "could destroy data) until fixed with ALTER TABLE "
                        "audit_logs MODIFY COLUMN and the gateway is restarted "
                        "(drift is rechecked only at schema ensure)"
                    ),
                },
            )
        ttl_ddl = _ttl_ddl(retention_days)
        if ttl_ddl is not None:
            await asyncio.wait_for(client.command(ttl_ddl), timeout=self._op_timeout)
            self._logger.info(
                "clickhouse_audit_ttl_applied",
                extra={"retention_days": retention_days},
            )
        elif await self._table_has_ttl(client):
            # Retention off but a TTL is already on the table (an operator
            # previously enabled retention, then returned the knob to 0):
            # never remove it implicitly — ClickHouse keeps expiring rows
            # until a human runs ALTER TABLE audit_logs REMOVE TTL. Warn
            # loudly instead of silently diverging from the configured
            # knob, but only when a TTL actually exists.
            self._logger.warning(
                "clickhouse_audit_ttl_not_applied",
                extra={
                    "hint": (
                        "audit_retention_days=0 leaves the existing table TTL "
                        "in place; run ALTER TABLE audit_logs REMOVE TTL "
                        "manually to retain rows forever"
                    )
                },
            )
        return issues

    async def _table_has_ttl(self, client: AsyncClient) -> bool:
        """Best-effort: True when SHOW CREATE TABLE contains a TTL clause."""
        try:
            result = await asyncio.wait_for(
                client.query(f"SHOW CREATE TABLE {_TABLE}"),
                timeout=self._op_timeout,
            )
        except Exception:
            self._logger.debug("clickhouse_audit_ttl_check_failed", exc_info=True)
            return False
        statement = " ".join(str(row[0]) for row in result.result_rows if row)
        return "TTL " in statement

    async def _ensure_columns(self, client: AsyncClient, database: str) -> list[str]:
        """Reconcile audit_logs columns against ``_COLUMN_DDL``; return drift.

        Compares ``system.columns`` names *and types* (never TTL — retention
        is applied separately). Missing columns are auto-added (the historic
        upgrade path) and reported as ``missing_column:<name>``; type
        mismatches are reported as ``type_mismatch:<name> expected=...
        actual=...`` and never auto-modified; columns present in the table
        but not in the expected schema are ``extra_column:<name>`` (harmless:
        inserts name their columns explicitly).
        """
        result = await client.query(
            "SELECT name, type FROM system.columns "
            "WHERE database = {db:String} AND table = 'audit_logs'",
            parameters={"db": database},
        )
        existing = {row[0]: row[1] for row in result.result_rows if row}
        issues: list[str] = []
        for name, ddl in _COLUMN_DDL.items():
            if name not in existing:
                await client.command(
                    f"ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS {name} {ddl}"
                )
                self._logger.info("clickhouse_audit_column_added", extra={"column": name})
                issues.append(f"missing_column:{name}")
                continue
            expected = _normalize_type(_column_type(ddl))
            actual = _normalize_type(existing[name])
            if actual != expected:
                issues.append(f"type_mismatch:{name} expected={expected} actual={actual}")
        for name in existing:
            if name not in _COLUMN_DDL:
                issues.append(f"extra_column:{name}")
        return issues

"""ClickHouse audit log writer: schema bootstrap, insert with spool fallback, query.

Fail-open design:

* Every request-path operation (insert) is bounded by ``asyncio.wait_for``
  so a ClickHouse outage costs at most ``_OP_TIMEOUT_SECONDS`` of latency —
  the row is then buffered to the local JSONL spool and the request proceeds.
* Client creation in clickhouse-connect is *not* lazy (it pings the server),
  so ``init()`` never raises: on failure the writer stays degraded and the
  background relay retries both client creation and the schema bootstrap.
* aiohttp-level ``sock_connect``/``sock_read`` timeouts are set as a second
  layer, but they do not bound DNS resolution (a stopped Docker container
  takes ~4s to NXDOMAIN), hence the outer ``wait_for`` is what actually
  guarantees bounded latency.

Multi-replica HA:

* Every replica owns a unique, replica-local spool file (``REPLICA_ID``).
* Every replica drains its own spool independently; all replicas can insert.
* Rows are replayed at least once; replay checks the row id in ClickHouse
  before inserting so a committed-but-timed-out insert is not duplicated.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import clickhouse_connect
from clickhouse_connect.driver.asyncclient import AsyncClient

from mcp_gateway.audit.schema import cap_details, normalize_event
from mcp_gateway.audit.spool import SpoolRelay, canonical_uuid
from mcp_gateway.metrics import record_audit_write, set_audit_spool_size

logger = logging.getLogger(__name__)

# How often each replica attempts to replay its own spool
_RELAY_TICK_SECONDS = 30

_TABLE = "audit_logs"

# aiohttp-level timeouts (TCP connect / socket read). DNS resolution is NOT
# covered by these (see module docstring) — the wait_for bound below is the
# real latency guarantee.
_HTTP_TIMEOUT_SECONDS = 3

# Hard bound for any single ClickHouse operation (client creation, DDL,
# insert, query). Fail-open requires a bounded worst case on the request path.
_OP_TIMEOUT_SECONDS = 5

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

    ``retention_days <= 0`` means "retain forever" (the historic behaviour):
    no TTL is applied. Re-applying the same TTL is idempotent in ClickHouse,
    so schema-ensure can run this on every startup/recovery. Returning the
    knob to 0 deliberately does NOT remove an existing TTL — see
    ``_ensure_schema``.
    """
    days = int(retention_days)
    if days <= 0:
        return None
    return f"ALTER TABLE {_TABLE} MODIFY TTL ts + INTERVAL {days} DAY"


def _column_type(ddl: str) -> str:
    """Strip a DDL default expression, leaving the ClickHouse type."""
    return re.sub(r"\s+DEFAULT\s+.*$", "", ddl, flags=re.IGNORECASE)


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


def _parse_url(url: str, user: str = "", password: str = "") -> dict[str, Any]:
    """Parse http[s]://[user:pass@]host:port into get_async_client kwargs.

    Credentials embedded in the URL are honoured (they were silently dropped
    before); the explicit ``user``/``password`` settings take precedence per
    field. Empty user/password omit the kwargs entirely, leaving the driver's
    server-default user ("default") and passwordless behaviour unchanged.
    """
    parsed = urlparse(url)
    kwargs: dict[str, Any] = {
        "host": parsed.hostname or "localhost",
        "port": parsed.port or 8123,
        "secure": parsed.scheme == "https",
    }
    resolved_user = user.strip() or (unquote(parsed.username) if parsed.username else "")
    resolved_password = password or (unquote(parsed.password) if parsed.password else "")
    if resolved_user:
        kwargs["username"] = resolved_user
    if resolved_password:
        kwargs["password"] = resolved_password
    return kwargs


def _url_without_credentials(url: str) -> str:
    """Scheme/host/port only, for log lines (the URL may embed a password)."""
    parsed = urlparse(url)
    host = parsed.hostname or "localhost"
    port = parsed.port or 8123
    return f"{parsed.scheme or 'http'}://{host}:{port}"


class ClickHouseAuditWriter:
    """Writes audit rows to ClickHouse; buffers to a local spool on failure.

    State machine: the writer is *ready* once a client exists and the table
    has been created. Anything short of that is degraded-but-running —
    inserts go to the spool, and ``drain_spool()`` (the relay tick) retries
    ``_ensure_ready()`` until ClickHouse comes back.

    Multi-replica HA: each replica drains only its own spool; all replicas can
    insert (fail-open).
    """

    def __init__(
        self,
        url: str,
        database: str,
        spool_path: Path,
        user: str = "",
        password: str = "",
        retention_days: int = 0,
        arguments_mode: str = "full",
        spool_max_bytes: int = 0,
    ) -> None:
        self._url = url
        self._database = database
        self._user = user
        self._password = password
        self._retention_days = int(retention_days)
        self._arguments_mode = arguments_mode
        self._spool = SpoolRelay(spool_path, max_bytes=spool_max_bytes)
        self._client: AsyncClient | None = None
        self._schema_ready = False
        self._relay_task: asyncio.Task[None] | None = None

    async def init(self) -> None:
        """Connect to ClickHouse and create the audit_logs table if absent.

        Never fatal: on failure the writer stays degraded (inserts spool to
        disk) and the background relay retries.
        """
        try:
            await self._ensure_ready()
        except Exception:
            logger.exception("clickhouse_audit_degraded")

    async def _ensure_ready(self) -> None:
        """(Re)create the client and ensure the table exists. Raises on failure."""
        if self._client is None:
            # clickhouse-connect pings the server during client creation, so
            # this can fail (and hang on DNS) — bound it.
            await asyncio.wait_for(self._create_client(), timeout=_OP_TIMEOUT_SECONDS)
        if not self._schema_ready:
            await self._ensure_schema()

    async def _create_client(self) -> None:
        # The database must exist before a client can bind to it, so a fresh
        # ClickHouse is bootstrapped with an unbound client first (this also
        # lets a wiped server self-heal on the next relay tick).
        connect_kwargs: dict[str, Any] = {
            "connect_timeout": _HTTP_TIMEOUT_SECONDS,
            "send_receive_timeout": _HTTP_TIMEOUT_SECONDS,
            **_parse_url(self._url, user=self._user, password=self._password),
        }
        bootstrap = await asyncio.wait_for(
            clickhouse_connect.get_async_client(**connect_kwargs),
            timeout=_OP_TIMEOUT_SECONDS,
        )
        try:
            await asyncio.wait_for(
                bootstrap.command(f"CREATE DATABASE IF NOT EXISTS {self._database}"),
                timeout=_OP_TIMEOUT_SECONDS,
            )
        finally:
            await bootstrap.close()
        self._client = await asyncio.wait_for(
            clickhouse_connect.get_async_client(database=self._database, **connect_kwargs),
            timeout=_OP_TIMEOUT_SECONDS,
        )

    async def _ensure_schema(self) -> None:
        """Create the audit_logs table; flips ``_schema_ready`` on success."""
        if self._schema_ready:
            return
        if self._client is None:
            raise RuntimeError("ClickHouse client not initialised")
        try:
            await asyncio.wait_for(self._client.command(_DDL), timeout=_OP_TIMEOUT_SECONDS)
            await asyncio.wait_for(self._ensure_columns(), timeout=_OP_TIMEOUT_SECONDS)
            ttl_ddl = _ttl_ddl(self._retention_days)
            if ttl_ddl is not None:
                await asyncio.wait_for(
                    self._client.command(ttl_ddl), timeout=_OP_TIMEOUT_SECONDS
                )
                logger.info(
                    "clickhouse_audit_ttl_applied",
                    extra={"retention_days": self._retention_days},
                )
            elif await self._table_has_ttl():
                # Retention off but a TTL is already on the table (an operator
                # previously enabled retention, then returned the knob to 0):
                # never remove it implicitly — ClickHouse keeps expiring rows
                # until a human runs ALTER TABLE audit_logs REMOVE TTL. Warn
                # loudly instead of silently diverging from the configured
                # knob, but only when a TTL actually exists.
                logger.warning(
                    "clickhouse_audit_ttl_not_applied",
                    extra={
                        "hint": (
                            "audit_retention_days=0 leaves the existing table TTL "
                            "in place; run ALTER TABLE audit_logs REMOVE TTL "
                            "manually to retain rows forever"
                        )
                    },
                )
        except Exception as exc:
            self._schema_ready = False
            if self._is_missing_database(exc):
                # A wiped ClickHouse volume invalidates the database this client
                # is bound to. Drop it so the next relay tick recreates both the
                # database and the client.
                await self._invalidate_client()
            logger.warning("clickhouse_audit_schema_failed", exc_info=True)
            raise
        self._schema_ready = True
        logger.info(
            "clickhouse_audit_table_ready", extra={"url": _url_without_credentials(self._url)}
        )

    async def _table_has_ttl(self) -> bool:
        """Best-effort: True when SHOW CREATE TABLE contains a TTL clause."""
        if self._client is None:
            return False
        try:
            result = await asyncio.wait_for(
                self._client.query(f"SHOW CREATE TABLE {_TABLE}"),
                timeout=_OP_TIMEOUT_SECONDS,
            )
        except Exception:
            logger.debug("clickhouse_audit_ttl_check_failed", exc_info=True)
            return False
        statement = " ".join(str(row[0]) for row in result.result_rows if row)
        return "TTL " in statement

    @staticmethod
    def _is_missing_database(exc: Exception) -> bool:
        """True when ClickHouse reports the configured database no longer exists."""
        text = f"{getattr(exc, 'code', '')} {exc}".lower()
        return (
            "unknown_database" in text
            or "database doesn't exist" in text
            or "database does not exist" in text
        )

    async def _invalidate_client(self) -> None:
        """Discard a client bound to a missing database so it can be recreated."""
        client, self._client = self._client, None
        self._schema_ready = False
        if client is not None:
            try:
                await client.close()
            except Exception:
                logger.debug("clickhouse_audit_client_close_failed", exc_info=True)

    async def _ensure_columns(self) -> None:
        """Add envelope columns missing from an older audit_logs table."""
        if self._client is None:
            raise RuntimeError("ClickHouse client not initialised")
        result = await self._client.query(
            "SELECT name FROM system.columns "
            "WHERE database = {db:String} AND table = 'audit_logs'",
            parameters={"db": self._database},
        )
        existing = {row[0] for row in result.result_rows}
        for name, ddl in _COLUMN_DDL.items():
            if name in existing:
                continue
            await self._client.command(
                f"ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS {name} {ddl}"
            )
            logger.info("clickhouse_audit_column_added", extra={"column": name})

    # -- Spool relay --------------------------------------------------------

    async def _relay_loop(self) -> None:
        """Periodically replay this replica's own spool, regardless of peers."""
        while True:
            await asyncio.sleep(_RELAY_TICK_SECONDS)
            try:
                await self.drain_spool()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("audit_relay_tick_failed")

    def start_relay_task(self) -> None:
        """Start the background per-replica spool replay task."""
        if self._relay_task is None or self._relay_task.done():
            self._relay_task = asyncio.create_task(self._relay_loop())

    async def stop_relay_task(self) -> None:
        """Stop the background spool replay task."""
        if self._relay_task is not None:
            self._relay_task.cancel()
            try:
                await self._relay_task
            except asyncio.CancelledError:
                pass
            self._relay_task = None

    async def close(self) -> None:
        await self.stop_relay_task()
        self._schema_ready = False
        if self._client is not None:
            await self._client.close()
            self._client = None

    @staticmethod
    def _build_row(
        *,
        actor_type: str,
        actor_id: str | None,
        actor_name: str | None,
        operation: str,
        status: str,
        reason: str | None,
        details: dict | None,
        workspace_id: int | None,
        ip: str | None,
        user_agent: str | None,
        trace_id: str | None = None,
        mcp_session_id: str | None = None,
        arguments_mode: str = "full",
    ) -> dict:
        # The reduction happens here, at row-build time, so the ClickHouse row,
        # the spool copy on failure, and any in-process consumer all see the
        # same (possibly reduced) details payload.
        event = normalize_event(
            operation=operation,
            status=status,
            reason=reason,
            details=details,
            workspace_id=workspace_id,
            actor_type=actor_type,
            actor_id=actor_id,
            actor_name=actor_name,
            arguments_mode=arguments_mode,
        )
        payload = cap_details(json.dumps(event["data"], default=str))
        return {
            "id": str(uuid.uuid4()),
            "ts": datetime.now(UTC),
            "workspace_id": workspace_id,
            "actor_type": actor_type,
            "actor_id": actor_id,
            "actor_name": event["actor_name"],
            "trace_id": trace_id,
            "mcp_session_id": mcp_session_id,
            "operation": operation,
            "dataset": event["dataset"],
            "category": event["category"],
            "action": event["action"],
            "status": status,
            "severity": event["severity"],
            "reason": event["reason"],
            "details": payload,
            "mcp_id": event["mcp_id"],
            "mcp_name": event["mcp_name"],
            "tool": event["tool"],
            "object_type": event["object_type"],
            "object_id": event["object_id"],
            "object_name": event["object_name"],
            "duration_ms": event["duration_ms"],
            "ip": ip,
            "user_agent": user_agent,
        }

    @staticmethod
    def _upgrade_spool_row(row: dict, *, arguments_mode: str = "full") -> dict:
        """Fill envelope columns on a row spooled before the schema change.

        Spool files outlive deployments, so a replay can carry the old shape
        (no ``dataset``/``severity``/``object_*``, and a ``details`` payload
        that still holds promoted keys such as ``mcp_id`` or raw ``args``).
        Re-running the normalizer upgrades it instead of failing the insert.
        """
        out: dict = dict(row)
        out["id"] = out.get("id") or str(uuid.uuid4())
        out["ts"] = out.get("ts") or datetime.now(UTC)
        out["actor_type"] = out.get("actor_type") or "unknown"
        out["operation"] = out.get("operation") or "unknown"
        out["status"] = out.get("status") or "ok"
        out["details"] = out.get("details") or "{}"
        if out.get("dataset"):
            return out

        raw = out.get("details")
        det: dict[str, Any]
        if isinstance(raw, dict):
            det = raw
        elif isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except (TypeError, ValueError):
                parsed = {}
            det = parsed if isinstance(parsed, dict) else {}
        else:
            det = {}

        event = normalize_event(
            operation=out["operation"],
            status=out["status"],
            reason=out.get("reason"),
            details=det,
            workspace_id=out.get("workspace_id"),
            actor_type=out["actor_type"],
            actor_id=out.get("actor_id"),
            actor_name=out.get("actor_name"),
            arguments_mode=arguments_mode,
        )
        for key in ("dataset", "category", "action", "severity", "object_type"):
            out[key] = event[key]
        for key in ("mcp_id", "mcp_name", "tool", "object_id", "object_name", "duration_ms"):
            # Never lose a value the old row already carried.
            if event[key] is not None:
                out[key] = event[key]
        out["details"] = cap_details(json.dumps(event["data"], default=str))
        return out

    # Ids per dedup IN-query during spool replay.
    _DEDUP_CHUNK = 500

    async def _existing_ids(self, row_ids: list[str]) -> set[str]:
        """Return the subset of *row_ids* already present in ClickHouse.

        One ``SELECT id ... WHERE id IN (...)`` per chunk of 500 ids, instead
        of a per-row ``SELECT count()`` full scan (audit_logs is a plain
        MergeTree ordered by (ts, actor_type, operation), so ``id`` is not
        indexed). Ids are validated as UUIDs before interpolation, so the
        inline list cannot inject SQL; non-UUID ids from legacy spool files
        cannot be checked and are treated as absent.
        """
        valid: list[str] = []
        for row_id in row_ids:
            if (canon := canonical_uuid(row_id)) is not None:
                valid.append(canon)
        if not valid:
            return set()
        if self._client is None:
            raise RuntimeError("ClickHouse client not initialised")
        found: set[str] = set()
        for start in range(0, len(valid), self._DEDUP_CHUNK):
            chunk = valid[start : start + self._DEDUP_CHUNK]
            in_list = ",".join(f"'{uid}'" for uid in chunk)
            result = await asyncio.wait_for(
                self._client.query(f"SELECT id FROM {_TABLE} WHERE id IN ({in_list})"),
                timeout=_OP_TIMEOUT_SECONDS,
            )
            found.update(
                canon
                for row in result.result_rows
                if row and (canon := canonical_uuid(row[0])) is not None
            )
        return found

    async def _has_id(self, row_id: str) -> bool:
        """True if an audit row with this id is already in ClickHouse.

        Replay skips such rows: an insert that timed out can still have been
        committed by ClickHouse, so re-sending it would duplicate the audit row.
        Non-UUID ids from legacy spool files cannot be checked and are treated
        as absent.
        """
        canonical = canonical_uuid(row_id)
        if canonical is None:
            return False
        return canonical in await self._existing_ids([canonical])

    async def _do_insert(self, row: dict) -> None:
        """Raw insert to ClickHouse (raises on failure), bounded by wait_for."""
        if self._client is None:
            raise RuntimeError("ClickHouse client not initialised")
        # ``row.get`` keeps spool files written before a schema change replayable.
        row = self._upgrade_spool_row(row, arguments_mode=self._arguments_mode)
        data = [[row.get(column) for column in _COLUMNS]]
        await asyncio.wait_for(
            self._client.insert(_TABLE, data, column_names=_COLUMNS),
            timeout=_OP_TIMEOUT_SECONDS,
        )

    async def insert(
        self,
        *,
        actor_type: str,
        actor_id: str | None,
        operation: str,
        status: str = "ok",
        reason: str | None = None,
        details: dict | None = None,
        workspace_id: int | None = None,
        ip: str | None = None,
        user_agent: str | None = None,
        actor_name: str | None = None,
        trace_id: str | None = None,
        mcp_session_id: str | None = None,
    ) -> None:
        """Build and insert one audit row; spool on failure.

        The whole path is fail-open: even a normalisation bug must cost the
        caller a log line, never a failed request.
        """
        row: dict | None = None
        started = time.perf_counter()
        try:
            row = self._build_row(
                actor_type=actor_type,
                actor_id=actor_id,
                actor_name=actor_name,
                operation=operation,
                status=status,
                reason=reason,
                details=details,
                workspace_id=workspace_id,
                ip=ip,
                user_agent=user_agent,
                trace_id=trace_id,
                mcp_session_id=mcp_session_id,
                arguments_mode=self._arguments_mode,
            )
            await self._do_insert(row)
            record_audit_write("ok", time.perf_counter() - started)
        except Exception as exc:
            logger.warning(
                "clickhouse_audit_insert_failed",
                extra={"operation": operation},
                exc_info=True,
            )
            if self._is_missing_database(exc):
                await self._invalidate_client()
            spooled = False
            if row is not None:
                spooled = self._spool.write(row)
                if spooled:
                    set_audit_spool_size(self._spool.size())
            elapsed = time.perf_counter() - started
            if spooled:
                record_audit_write("spooled", elapsed)
            else:
                # A failed spool write loses the row entirely — never report it
                # as safely buffered.
                logger.error("clickhouse_audit_spool_failed", extra={"operation": operation})
                record_audit_write("failed", elapsed)

    async def drain_spool(self) -> None:
        """Relay tick: recover the writer if degraded, then drain the spool.

        Called every ~30s from the background relay task. Stops draining at
        the first row that still fails (ClickHouse down again) and re-spools
        the remainder for the next attempt.

        Each replica owns a unique spool file, so all replicas replay their own
        rows; there is no cluster-wide drain leader.
        """
        if self._client is None or not self._schema_ready:
            try:
                await self._ensure_ready()
            except Exception:
                return  # still down; spool keeps buffering
        drained = await self._spool.drain(self)
        set_audit_spool_size(self._spool.size())
        if not drained:
            # Rows still failing with the writer "ready" — e.g. the database or
            # table vanished (wiped volume). Drop the client so the next tick
            # recreates the database and schema instead of reusing a stale
            # connection bound to a database that no longer exists.
            await self._invalidate_client()

    async def query(self, sql: str, params: dict | None = None) -> list[dict]:
        """Execute a SELECT and return rows as a list of dicts."""
        if self._client is None or not self._schema_ready:
            raise AuditStoreUnavailable("audit store unavailable")
        try:
            result = await asyncio.wait_for(
                self._client.query(sql, parameters=params or {}),
                timeout=_OP_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            if self._is_missing_database(exc):
                # The viewer returns 503; the next relay tick recreates the
                # database/client and the audit_logs table.
                await self._invalidate_client()
            raise
        cols = result.column_names
        return [dict(zip(cols, row, strict=False)) for row in result.result_rows]


class AuditStoreUnavailable(RuntimeError):
    """The ClickHouse audit store cannot serve a query right now."""


# ---------------------------------------------------------------------------
# Module-level singleton — set by main.py lifespan, read by proxy/audit.py
# ---------------------------------------------------------------------------

_writer: ClickHouseAuditWriter | None = None


def get_writer() -> ClickHouseAuditWriter | None:
    return _writer


def set_writer(w: ClickHouseAuditWriter | None) -> None:
    global _writer
    _writer = w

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
* A failed insert stamps a circuit breaker: for ``_BREAKER_WINDOW_SECONDS``
  further inserts spool immediately without attempting ClickHouse (counter
  ``gateway_audit_breaker_spooled_total``), then one half-open probe is
  allowed through. Worst-case request-path latency during an outage is thus
  one ``_OP_TIMEOUT_SECONDS`` stall per breaker window, not one per row.
* Schema ensure compares ``system.columns`` names/types against
  ``_COLUMN_DDL`` (drift detection). Missing columns are auto-added;
  type mismatches are a loud error state (``clickhouse_audit_schema_drift``
  log + ``gateway_audit_schema_drift_issues`` gauge): reads keep working,
  writes spool without attempting an insert that ClickHouse would reject,
  until an operator fixes the column type **and restarts the gateway**
  (drift is rechecked only when the schema is ensured at startup/recovery).
  Types are never auto-modified — narrowing a column could destroy data.
* Request-path inserts coalesce: ``insert()`` enqueues its row and awaits
  its own batch's outcome (shielded from caller cancellation, so a
  cancelled caller never strands the row). A background flusher groups
  queued rows (``_BATCH_MAX_ROWS`` / ``_BATCH_WINDOW_SECONDS``) into one
  multi-row ClickHouse insert, spooling per-row on failure. Durability
  before return is preserved exactly: when ``insert()`` returns, the row
  is in ClickHouse or in the spool. Latency bound: a sequential insert
  returns after its collect window (≤50ms) plus the batch insert (bounded
  by the same 5s ``wait_for``); a row queued behind an in-flight batch
  waits at most that batch's duration longer. The flusher loop survives
  any row/batch exception (spooling unresolved rows exactly once and
  continuing), so the shielded await cannot hang on a dead flusher.
  Breaker-open and drift fast paths bypass the queue entirely.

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
from mcp_gateway.config_registry import resolve_clickhouse_credentials
from mcp_gateway.metrics import (
    record_audit_breaker_spooled,
    record_audit_write,
    set_audit_schema_drift_issues,
)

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

# How long after a failed insert the circuit breaker fast-fails to the spool
# without attempting ClickHouse. Instance-overridable (``_breaker_window``)
# for tests; the relay tick has the same cadence, so a spool drain is the
# natural half-open probe.
_BREAKER_WINDOW_SECONDS = 30

# Bound for client ``close()`` calls: cleanup must never hang shutdown (or a
# relay tick invalidating a stale client). Shorter than the operation bound
# because a close that takes seconds is already a wedged transport; the
# socket is abandoned and garbage-collected rather than awaited.
_CLOSE_TIMEOUT_SECONDS = 2

# Coalescing-insert batching: the flusher waits at most this long for more
# rows after the first queued row, and never sends more than this many rows
# per ClickHouse insert. 50ms keeps the added request-path latency
# negligible while collapsing concurrent audit bursts (the common case:
# many handlers finishing at once) into single-digit inserts.
_BATCH_WINDOW_SECONDS = 0.05
_BATCH_MAX_ROWS = 250

# Overall bound for draining the coalescing queue during writer close:
# queued batches flush normally until this deadline, then any remainder
# (queued or in-flight) is spooled so shutdown stays bounded and no row or
# awaiting caller is stranded.
_FLUSH_TIMEOUT_SECONDS = 5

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

# One coalescing-queue entry: (built row, operation, insert() entry time,
# future resolved once the row is in ClickHouse or spooled).
_QueueItem = tuple[dict, str, float, "asyncio.Future[None]"]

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
    ``_ensure_schema``.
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
        retention_days: int = 90,
        arguments_mode: str = "full",
        spool_max_bytes: int = 0,
        bootstrap_user: str = "",
        bootstrap_password: str = "",
        writer_user: str = "",
        writer_password: str = "",
        reader_user: str = "",
        reader_password: str = "",
    ) -> None:
        self._url = url
        self._database = database
        # Per-role credentials (T28a): each specific pair wins for its role,
        # an unset pair falls back to the legacy user/password pair, so a
        # single-credential deployment resolves every role to that pair.
        # ``user``/``password`` stay the legacy pair for existing callers.
        self._bootstrap_user, self._bootstrap_password = resolve_clickhouse_credentials(
            bootstrap_user, bootstrap_password, user, password
        )
        self._writer_user, self._writer_password = resolve_clickhouse_credentials(
            writer_user, writer_password, user, password
        )
        self._reader_user, self._reader_password = resolve_clickhouse_credentials(
            reader_user, reader_password, user, password
        )
        # Back-compat aliases: the primary (writer) identity.
        self._user = self._writer_user
        self._password = self._writer_password
        self._retention_days = int(retention_days)
        self._arguments_mode = arguments_mode
        self._spool = SpoolRelay(spool_path, max_bytes=spool_max_bytes)
        # Writer client (INSERTs + dedupe SELECTs), bootstrap client
        # (schema DDL at ensure/recovery), and a lazily created reader
        # client (admin queries). ``_client`` is the writer client and
        # stays the test-injection seam for writers built without
        # ``_create_client`` (see ``_schema_client``).
        self._client: AsyncClient | None = None
        self._bootstrap_client: AsyncClient | None = None
        self._reader_client: AsyncClient | None = None
        self._schema_ready = False
        self._relay_task: asyncio.Task[None] | None = None
        # Schema drift detected at the last ensure (issue strings, see
        # ``_ensure_columns``). ``_drift_blocking`` is True only for type
        # mismatches, which gate writes to the spool; missing columns are
        # auto-added and extra columns are harmless to explicit-column
        # inserts, so neither blocks.
        self.schema_drift: list[str] = []
        self._drift_blocking = False
        # Circuit breaker state. ``_clock``/``_breaker_window`` are instance
        # attributes so tests can inject a fake clock instead of sleeping.
        self._clock = time.monotonic
        self._breaker_window = float(_BREAKER_WINDOW_SECONDS)
        self._close_timeout = float(_CLOSE_TIMEOUT_SECONDS)
        self._last_ch_failure_at: float | None = None
        self._probe_in_flight = False
        # Coalescing-insert queue (created lazily by ``_start_flusher`` in
        # async context so the queue/event bind to the running loop).
        # Items are (row, operation, started_at, future); ``started_at`` is
        # the insert() entry timestamp for per-row outcome metrics.
        self._queue: asyncio.Queue[tuple[dict, str, float, asyncio.Future[None]]] | None = None
        self._flusher_task: asyncio.Task[None] | None = None
        self._idle_event: asyncio.Event | None = None
        self._pending = 0
        self._current_batch: list[tuple[dict, str, float, asyncio.Future[None]]] = []
        self._closed = False
        self._flush_timeout = float(_FLUSH_TIMEOUT_SECONDS)

    async def init(self) -> None:
        """Connect to ClickHouse and create the audit_logs table if absent.

        Never fatal: on failure the writer stays degraded (inserts spool to
        disk) and the background relay retries.
        """
        try:
            await self._ensure_ready()
        except Exception:
            logger.exception("clickhouse_audit_degraded")
        # The flusher must run even when degraded (it spools batches while
        # the relay works on recovery); also started lazily on first insert.
        self._start_flusher()

    async def _ensure_ready(self) -> None:
        """(Re)create the client and ensure the table exists. Raises on failure."""
        if self._client is None:
            # clickhouse-connect pings the server during client creation, so
            # this can fail (and hang on DNS) — bound it.
            await asyncio.wait_for(self._create_client(), timeout=_OP_TIMEOUT_SECONDS)
        if not self._schema_ready:
            await self._ensure_schema()

    def _connect_kwargs(self, user: str, password: str) -> dict[str, Any]:
        """``get_async_client`` kwargs for one role's credentials."""
        return {
            "connect_timeout": _HTTP_TIMEOUT_SECONDS,
            "send_receive_timeout": _HTTP_TIMEOUT_SECONDS,
            **_parse_url(self._url, user=user, password=password),
        }

    def _schema_client(self) -> AsyncClient | None:
        """Client for schema DDL: the bootstrap client when one was created.

        Falls back to the writer client so test-injected writers (which set
        ``_client`` directly and never call ``_create_client``) keep working;
        the real ``_create_client`` path always sets the bootstrap client.
        """
        return self._bootstrap_client if self._bootstrap_client is not None else self._client

    async def _create_client(self) -> None:
        # The database must exist before a client can bind to it, so a fresh
        # ClickHouse is bootstrapped with an unbound client first (this also
        # lets a wiped server self-heal on the next relay tick). CREATE
        # DATABASE and all later schema DDL run as the bootstrap identity;
        # the steady-state writer client below only inserts and dedupes.
        bootstrap_kwargs = self._connect_kwargs(self._bootstrap_user, self._bootstrap_password)
        writer_kwargs = self._connect_kwargs(self._writer_user, self._writer_password)
        bootstrap = await asyncio.wait_for(
            clickhouse_connect.get_async_client(**bootstrap_kwargs),
            timeout=_OP_TIMEOUT_SECONDS,
        )
        try:
            await asyncio.wait_for(
                bootstrap.command(f"CREATE DATABASE IF NOT EXISTS {self._database}"),
                timeout=_OP_TIMEOUT_SECONDS,
            )
        finally:
            await self._close_client(bootstrap)
        bootstrap_client: AsyncClient | None = None
        try:
            bootstrap_client = await asyncio.wait_for(
                clickhouse_connect.get_async_client(database=self._database, **bootstrap_kwargs),
                timeout=_OP_TIMEOUT_SECONDS,
            )
            self._bootstrap_client = bootstrap_client
            self._client = await asyncio.wait_for(
                clickhouse_connect.get_async_client(database=self._database, **writer_kwargs),
                timeout=_OP_TIMEOUT_SECONDS,
            )
        except BaseException:
            # Never leak a half-built pair: close whatever was created and
            # leave both slots empty so the next relay tick retries cleanly.
            # Cancellation propagates after cleanup, exactly as a failure.
            if bootstrap_client is not None:
                await self._close_client(bootstrap_client)
            self._bootstrap_client = None
            self._client = None
            raise

    async def _get_reader_client(self) -> AsyncClient:
        """Return the reader client, creating it on first use.

        Lazy so wrong reader credentials degrade only admin reads (503),
        never writer init. Creation is bounded like every other operation;
        concurrent first-use races keep the first client and close the loser.
        """
        if self._reader_client is not None:
            return self._reader_client
        reader_kwargs = self._connect_kwargs(self._reader_user, self._reader_password)
        client = await asyncio.wait_for(
            clickhouse_connect.get_async_client(database=self._database, **reader_kwargs),
            timeout=_OP_TIMEOUT_SECONDS,
        )
        if self._reader_client is None:
            self._reader_client = client
            return client
        await self._close_client(client)
        return self._reader_client

    def audit_readiness(self) -> str:
        """Readiness state for the /readyz audit leg; never touches ClickHouse.

        ``ok`` only when a writer client exists, the schema is ready, no
        blocking schema drift is recorded, no uncleared ClickHouse failure
        stamp is recorded, and the writer is not closing. The stamp is
        cleared only by a successful insert/probe (``_note_ch_success``):
        the circuit-breaker window expiring alone must not flip the leg
        back to ``ok`` during a sustained outage with no write traffic,
        or a dead writer would flap ready between window expiry and the
        next failed probe restamping it. Anything short of that is
        ``unavailable`` (degraded/spooling). ``not_configured`` is the
        health layer's verdict when no writer is installed at all.
        """
        if self._closed or self._client is None or not self._schema_ready:
            return "unavailable"
        if self._drift_blocking or self._last_ch_failure_at is not None:
            return "unavailable"
        return "ok"

    def spool_pending_meta(self) -> dict[str, Any] | None:
        """Spool-pending metadata for audit API responses, or None when clean.

        Returns pending events/bytes/oldest-age when the spool holds rows
        or the writer is degraded (``audit_readiness() != "ok"``); ``None``
        on the clean fast path (empty spool, writer ok) so successful audit
        responses carry no extra field. Spooled rows are never merged into
        reads — they become visible only after replay (see the operations
        docs); this metadata only surfaces the invisibility window.
        Never raises.
        """
        try:
            snapshot = self._spool.pending_snapshot()
            if snapshot.pending_events <= 0 and self.audit_readiness() == "ok":
                return None
            return {
                "pending_events": snapshot.pending_events,
                "pending_bytes": snapshot.pending_bytes,
                "oldest_age_seconds": snapshot.oldest_age_seconds,
            }
        except Exception:  # noqa: BLE001 - metadata must never fail a read
            logger.debug("audit_spool_pending_meta_failed", exc_info=True)
            return None

    async def _ensure_schema(self) -> list[str]:
        """Create the audit_logs table; flips ``_schema_ready`` on success.

        Returns the schema drift issues detected (also stored on
        ``self.schema_drift``): empty on a fresh or perfectly matching
        table. Type mismatches do not raise — the table exists and reads
        keep working — but they set ``_drift_blocking`` so writes spool
        until an operator fixes the column type.
        """
        if self._schema_ready:
            return list(self.schema_drift)
        client = self._schema_client()
        if client is None:
            raise RuntimeError("ClickHouse client not initialised")
        self.schema_drift = []
        self._drift_blocking = False
        try:
            await asyncio.wait_for(client.command(_DDL), timeout=_OP_TIMEOUT_SECONDS)
            issues = await asyncio.wait_for(self._ensure_columns(), timeout=_OP_TIMEOUT_SECONDS)
            self.schema_drift = issues
            self._drift_blocking = any(issue.startswith("type_mismatch:") for issue in issues)
            set_audit_schema_drift_issues(len(issues))
            if issues:
                log = logger.error if self._drift_blocking else logger.warning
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
            ttl_ddl = _ttl_ddl(self._retention_days)
            if ttl_ddl is not None:
                await asyncio.wait_for(client.command(ttl_ddl), timeout=_OP_TIMEOUT_SECONDS)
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
        return issues

    async def _table_has_ttl(self) -> bool:
        """Best-effort: True when SHOW CREATE TABLE contains a TTL clause."""
        client = self._schema_client()
        if client is None:
            return False
        try:
            result = await asyncio.wait_for(
                client.query(f"SHOW CREATE TABLE {_TABLE}"),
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

    async def _close_client(self, client: AsyncClient | None) -> None:
        """Close *client* best-effort, bounded so cleanup can never hang.

        A close that outlives ``_close_timeout`` is a wedged transport; the
        socket is abandoned (and GC'd) instead of blocking shutdown, a relay
        tick, or client recreation.
        """
        if client is None:
            return
        try:
            await asyncio.wait_for(client.close(), timeout=self._close_timeout)
        except Exception:
            logger.debug("clickhouse_audit_client_close_failed", exc_info=True)

    async def _invalidate_client(self) -> None:
        """Discard every client bound to a missing database for recreation.

        Writer, bootstrap and reader clients are all bound to the same
        database, so a missing-database error invalidates all three; the
        next relay tick recreates writer+bootstrap, and the reader client
        is recreated lazily on its next query.
        """
        clients = [
            client
            for client in (self._client, self._bootstrap_client, self._reader_client)
            if client is not None
        ]
        self._client = None
        self._bootstrap_client = None
        self._reader_client = None
        self._schema_ready = False
        # Dedupe aliased clients (test injection may share one object).
        await asyncio.gather(
            *(self._close_client(client) for client in {id(c): c for c in clients}.values()),
            return_exceptions=True,
        )

    async def _ensure_columns(self) -> list[str]:
        """Reconcile audit_logs columns against ``_COLUMN_DDL``; return drift.

        Compares ``system.columns`` names *and types* (never TTL — retention
        is applied separately). Missing columns are auto-added (the historic
        upgrade path) and reported as ``missing_column:<name>``; type
        mismatches are reported as ``type_mismatch:<name> expected=...
        actual=...`` and never auto-modified; columns present in the table
        but not in the expected schema are ``extra_column:<name>`` (harmless:
        inserts name their columns explicitly).
        """
        client = self._schema_client()
        if client is None:
            raise RuntimeError("ClickHouse client not initialised")
        result = await client.query(
            "SELECT name, type FROM system.columns "
            "WHERE database = {db:String} AND table = 'audit_logs'",
            parameters={"db": self._database},
        )
        existing = {row[0]: row[1] for row in result.result_rows if row}
        issues: list[str] = []
        for name, ddl in _COLUMN_DDL.items():
            if name not in existing:
                await client.command(
                    f"ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS {name} {ddl}"
                )
                logger.info("clickhouse_audit_column_added", extra={"column": name})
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
        self._start_flusher()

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
        # Stop accepting coalesced inserts (they spool directly from here),
        # drain what is already queued with a bounded overall timeout, then
        # spool any remainder before the client goes away.
        self._closed = True
        self._schema_ready = False
        await self._flush_pending()
        clients = [
            client
            for client in (self._client, self._bootstrap_client, self._reader_client)
            if client is not None
        ]
        self._client = None
        self._bootstrap_client = None
        self._reader_client = None
        await asyncio.gather(
            *(self._close_client(client) for client in {id(c): c for c in clients}.values()),
            return_exceptions=True,
        )
        # Release the spool's cross-process flock last, after any remainder
        # has been spooled by _flush_pending above.
        spool_close = getattr(self._spool, "close", None)
        if spool_close is not None:
            spool_close()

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
            except TypeError, ValueError:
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

        Runs on the writer client (writer role needs SELECT for dedupe).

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

    # -- circuit breaker ------------------------------------------------------
    #
    # A failed insert stamps ``_last_ch_failure_at``; while the stamp is
    # inside the window, ``insert`` spools without attempting ClickHouse.
    # After the window one caller becomes the half-open probe
    # (``_probe_in_flight``); concurrent callers keep spooling, so recovery
    # cannot stampede a still-dead ClickHouse with parallel 5s stalls. A
    # probe success clears the stamp; a failure re-stamps it. The spool
    # relay's drain is an ungated probe of its own (it runs every window)
    # and its success clears the stamp via ``_do_insert``.

    def _breaker_open(self) -> bool:
        """True while inserts must fast-fail to the spool (no CH attempt)."""
        if self._probe_in_flight:
            return True
        if self._last_ch_failure_at is None:
            return False
        return (self._clock() - self._last_ch_failure_at) < self._breaker_window

    def _stamp_ch_failure(self) -> None:
        self._last_ch_failure_at = self._clock()

    def _note_ch_success(self) -> None:
        self._last_ch_failure_at = None
        self._probe_in_flight = False

    def _spool_row(self, row: dict, operation: str, started: float) -> None:
        """Spool one built row and record the outcome metric for it."""
        elapsed = time.perf_counter() - started
        if self._spool.write(row):
            # The spool publishes its own pending gauges on write (T28b).
            record_audit_write("spooled", elapsed)
        else:
            # A failed spool write loses the row entirely — never report it
            # as safely buffered.
            logger.error("clickhouse_audit_spool_failed", extra={"operation": operation})
            record_audit_write("failed", elapsed)

    async def _do_insert(self, row: dict) -> None:
        """Raw single-row insert (raises on failure), bounded by wait_for.

        Kept for the spool relay's per-row replay path; the request path
        goes through the coalescing flusher's ``_do_insert_batch``.
        """
        await self._do_insert_batch([row])

    async def _do_insert_batch(self, rows: list[dict]) -> None:
        """Raw multi-row insert to ClickHouse (raises on failure), bounded.

        Stamps the circuit breaker on failure and clears it on success.
        Callers that must not hammer a dead store gate on ``_breaker_open``
        (the request path in ``insert``/the flusher) or on their own cadence
        (the spool relay, once per tick).
        """
        if not rows:
            return
        if self._client is None:
            raise RuntimeError("ClickHouse client not initialised")
        # ``row.get`` keeps spool files written before a schema change replayable.
        data = [
            [
                self._upgrade_spool_row(row, arguments_mode=self._arguments_mode).get(column)
                for column in _COLUMNS
            ]
            for row in rows
        ]
        try:
            await asyncio.wait_for(
                self._client.insert(_TABLE, data, column_names=_COLUMNS),
                timeout=_OP_TIMEOUT_SECONDS,
            )
        except asyncio.CancelledError:
            # Caller cancellation is not a ClickHouse failure; ``insert``
            # still spools the row, but the breaker must not open for it.
            raise
        except Exception:
            self._stamp_ch_failure()
            raise
        self._note_ch_success()

    # -- coalescing flusher ---------------------------------------------------
    #
    # ``insert()`` enqueues (row, operation, started, future) and awaits the
    # future shielded, so its durable-before-return contract is unchanged:
    # the future resolves only after the batch containing the row has been
    # inserted into ClickHouse or every row in it has been spooled. The
    # flusher is the only task that sets ``_probe_in_flight`` (around a
    # half-open batch attempt); concurrent inserts see ``_breaker_open()``
    # and spool via the fast path, exactly as before.

    def _start_flusher(self) -> None:
        """Start the coalescing flusher task if not already running."""
        if self._closed:
            return
        if self._flusher_task is not None and not self._flusher_task.done():
            return
        if self._queue is None:
            self._queue = asyncio.Queue()
            self._idle_event = asyncio.Event()
            self._idle_event.set()
        elif self._current_batch:
            # Belt-and-suspenders (the loop survives row/batch errors): a
            # previous flusher died owning these rows. Requeue them now —
            # before whatever the caller is about to enqueue — so they are
            # processed ahead of newer rows. Pending counts are unchanged.
            orphans, self._current_batch = self._current_batch, []
            for item in orphans:
                if not item[3].done():
                    self._queue.put_nowait(item)
        self._flusher_task = asyncio.create_task(self._flusher_loop())

    def _resolve_item(self, item: _QueueItem) -> None:
        """Resolve one queued row's future and release its pending slot."""
        future = item[3]
        if future.done():
            return
        future.set_result(None)
        self._pending -= 1
        if self._pending <= 0:
            self._pending = 0
            if self._idle_event is not None:
                self._idle_event.set()

    def _spool_and_resolve(self, item: _QueueItem, handled: set[int], idx: int) -> None:
        """Spool one batch item exactly once, then resolve its future.

        ``handled`` gains ``idx`` in a ``finally`` — even if spooling itself
        raises unexpectedly (counted ``failed``, mirroring ``_spool_row``'s
        own spool-write-failure accounting) — so the flusher loop's
        error handler never re-spools an item this already attempted.
        """
        try:
            self._spool_row(item[0], item[1], item[2])
        except Exception:
            logger.exception("clickhouse_audit_flusher_spool_failed")
            record_audit_write("failed", time.perf_counter() - item[2])
        finally:
            handled.add(idx)
            self._resolve_item(item)

    async def _collect_batch(self) -> list[_QueueItem]:
        """Take the first queued row, then gather more within the window."""
        if self._queue is None:
            raise RuntimeError("audit queue is not initialized")
        batch: list[_QueueItem] = [await self._queue.get()]
        # Publish immediately: if close() cancels the flusher mid-collect,
        # its leftover pass must see (and spool) the already-taken rows.
        self._current_batch = batch
        if self._drift_blocking or self._breaker_open():
            # Fast paths spool at process time; don't hold rows for the window.
            while len(batch) < _BATCH_MAX_ROWS:
                try:
                    batch.append(self._queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            return batch
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _BATCH_WINDOW_SECONDS
        while len(batch) < _BATCH_MAX_ROWS:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                batch.append(await asyncio.wait_for(self._queue.get(), timeout=remaining))
            except TimeoutError:
                break
        return batch

    async def _process_batch(self, batch: list[_QueueItem], handled: set[int]) -> None:
        """Insert one collected batch, or spool it; always resolves futures.

        ``handled`` collects batch indices already spooled/resolved here,
        so the flusher loop's unexpected-error handler spools only the
        remainder — never double-spooling an item processed before a raise.
        """
        # Re-check fast-path gates at attempt time: state may have changed
        # while the batch was being collected.
        if self._drift_blocking:
            for idx, item in enumerate(batch):
                self._spool_and_resolve(item, handled, idx)
            return
        if self._breaker_open():
            for idx, item in enumerate(batch):
                record_audit_breaker_spooled()
                self._spool_and_resolve(item, handled, idx)
            return
        # Half-open: this batch is the single probe (the flusher is the only
        # task that can be here, and the flag is set with no intervening
        # await, so concurrent inserts keep fast-failing to the spool).
        probing = self._last_ch_failure_at is not None
        if probing:
            self._probe_in_flight = True
        try:
            await self._do_insert_batch([row for row, _op, _started, _f in batch])
        except asyncio.CancelledError:
            # Shutdown cancels the flusher mid-batch; close() spools
            # ``_current_batch`` leftovers, so futures stay unresolved here.
            raise
        except Exception as exc:
            logger.warning(
                "clickhouse_audit_insert_failed",
                extra={"rows": len(batch)},
                exc_info=True,
            )
            if self._is_missing_database(exc):
                await self._invalidate_client()
            for idx, item in enumerate(batch):
                self._spool_and_resolve(item, handled, idx)
        else:
            for idx, item in enumerate(batch):
                record_audit_write("ok", time.perf_counter() - item[2])
                handled.add(idx)
                self._resolve_item(item)
        finally:
            if probing:
                self._probe_in_flight = False

    async def _flusher_loop(self) -> None:
        """Collect and process batches forever (until cancelled by close()).

        Unkillable by row/batch errors: any ``Exception`` from collecting
        or processing spools exactly the still-unresolved items of the
        current batch (``_current_batch`` — published by ``_collect_batch``
        the moment it takes its first row, so a collect failure after that
        point is covered too), resolves their futures, and the loop
        continues with the next collect. ``CancelledError`` still
        propagates: shutdown owns the unresolved remainder via close()'s
        leftover pass.
        """
        while True:
            handled: set[int] = set()
            try:
                batch = await self._collect_batch()
                await self._process_batch(batch, handled)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("clickhouse_audit_flusher_batch_failed")
                for idx, item in enumerate(list(self._current_batch)):
                    if idx in handled or item[3].done():
                        continue
                    self._spool_and_resolve(item, handled, idx)
            finally:
                # Retain an unresolved batch when cancelled mid-process:
                # close()'s leftover pass owns spooling those rows.
                if self._current_batch and all(item[3].done() for item in self._current_batch):
                    self._current_batch = []

    async def _flush_pending(self) -> None:
        """Bounded shutdown drain of the coalescing queue.

        Lets the flusher finish queued batches within ``_flush_timeout``
        overall; on timeout the flusher is cancelled and every leftover
        (queued rows plus the in-flight batch) is spooled here, resolving
        their futures so no ``insert()`` caller hangs and no row is lost.
        """
        if self._queue is None or self._idle_event is None:
            return
        try:
            await asyncio.wait_for(self._idle_event.wait(), timeout=self._flush_timeout)
        except TimeoutError:
            logger.warning(
                "clickhouse_audit_shutdown_flush_timeout",
                extra={"pending": self._pending},
            )
        if self._flusher_task is not None:
            # Let a just-created flusher task run its first step (it was
            # queued via call_soon before this sleep(0) wake-up) so the
            # cancel lands at a suspension point, not on an unstarted task.
            await asyncio.sleep(0)
            self._flusher_task.cancel()
            try:
                await self._flusher_task
            except asyncio.CancelledError:
                pass
            except Exception:
                # A flusher that died with a stored exception must not take
                # close() down with it: the leftover pass below (and the
                # client close after it) always runs.
                logger.exception("clickhouse_audit_flusher_task_failed")
            self._flusher_task = None
        leftovers = list(self._current_batch)
        self._current_batch = []
        while True:
            try:
                leftovers.append(self._queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        for item in leftovers:
            if item[3].done():
                continue
            try:
                self._spool_row(item[0], item[1], item[2])
            except Exception:
                logger.exception("clickhouse_audit_shutdown_spool_failed")
                record_audit_write("failed", time.perf_counter() - item[2])
            self._resolve_item(item)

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

        Fast-fail paths spool without a ClickHouse attempt when (a) schema
        type drift blocks writes (see ``_ensure_schema``) or (b) the circuit
        breaker is open inside its window — in both cases the row is durable
        in the spool and replays once the store is healthy/corrected.

        Otherwise the row is enqueued to the coalescing flusher and this
        call awaits its batch's outcome (shielded): when ``insert()``
        returns normally the row is in ClickHouse or spooled, exactly as
        with the previous single-row path. The future never carries an
        exception — spooling counts as handled, per the long-standing
        fail-open contract — so the only way out via exception is caller
        cancellation, which still leaves the row owned by the flusher.
        """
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
        except Exception:
            logger.warning(
                "clickhouse_audit_insert_failed",
                extra={"operation": operation},
                exc_info=True,
            )
            record_audit_write("failed", time.perf_counter() - started)
            return
        if self._drift_blocking:
            # Type drift already logged loudly at schema ensure; spooling is
            # the safe state until an operator fixes the column type.
            self._spool_row(row, operation, started)
            return
        if self._breaker_open():
            record_audit_breaker_spooled()
            logger.warning(
                "clickhouse_audit_breaker_open_spooled",
                extra={"operation": operation},
            )
            self._spool_row(row, operation, started)
            return
        if self._closed:
            # Writer is shutting down (queue already flushed/closed): spool
            # directly, mirroring the degraded no-client path.
            self._spool_row(row, operation, started)
            return
        # Coalesce: enqueue and await this row's batch outcome. No await
        # between the checks above and the enqueue, so close() cannot
        # interleave a flush between the gate checks and put_nowait.
        self._start_flusher()
        if self._queue is None:
            raise RuntimeError("audit queue is not initialized")
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._pending += 1
        if self._idle_event is not None:
            self._idle_event.clear()
        self._queue.put_nowait((row, operation, started, future))
        await asyncio.shield(future)

    async def drain_spool(self) -> None:
        """Relay tick: recover the writer if degraded, then drain the spool.

        Called every ~30s from the background relay task. Stops draining at
        the first row that still fails (ClickHouse down again) and re-spools
        the remainder for the next attempt.

        Each replica owns a unique spool file, so all replicas replay their own
        rows; there is no cluster-wide drain leader.
        """
        try:
            if self._client is None or not self._schema_ready:
                try:
                    await self._ensure_ready()
                except Exception:  # noqa: BLE001 - writer still down; spool keeps buffering
                    return  # still down; spool keeps buffering
            if self._drift_blocking:
                # Type drift: replaying would fail every row and quarantine them
                # after 5 attempts. Rows stay spooled until an operator fixes the
                # column type and a later ensure comes back clean.
                logger.debug("clickhouse_audit_drain_skipped_schema_drift")
                return
            drained = await self._spool.drain(self)
        finally:
            # Bounded periodic recompute (every relay tick, incl. the
            # degraded early-return paths above): refreshes oldest-age even
            # when nothing mutated, from O(1) counters only. Never raises.
            self._spool.publish_pending()
        if not drained:
            # Rows still failing with the writer "ready" — e.g. the database or
            # table vanished (wiped volume). Drop the client so the next tick
            # recreates the database and schema instead of reusing a stale
            # connection bound to a database that no longer exists.
            await self._invalidate_client()

    async def query(self, sql: str, params: dict | None = None) -> list[dict]:
        """Execute a SELECT as the reader identity; rows as a list of dicts.

        Readiness still gates on the writer/schema state exactly as before
        (a degraded writer 503s the viewer), but the SELECT itself runs on
        the separate reader client, so reader credentials can never write.
        """
        if self._client is None or not self._schema_ready:
            raise AuditStoreUnavailable("audit store unavailable")
        try:
            client = await self._get_reader_client()
            result = await asyncio.wait_for(
                client.query(sql, parameters=params or {}),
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

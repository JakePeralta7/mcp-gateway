"""Service-free checks for ClickHouse schema drift + circuit breaker.

Covers Task 15 (drift-detection and breaker parts; insert batching shipped
blocked — see the task report): fake-client unit tests for drift reporting
in ``_ensure_schema``/``_ensure_columns``, breaker fast-fail with an injected
clock (insert attempt counts via a spy fake), the half-open single-probe
rule, and bounded client close. Real-ClickHouse drift behaviour lives in
``tests/e2e/test_audit_drift.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
from pathlib import Path

from mcp_gateway.audit.clickhouse import ClickHouseAuditWriter
from mcp_gateway.audit.clickhouse_schema import _COLUMN_DDL, _column_type
from mcp_gateway.metrics import registry


def _expected_columns() -> dict[str, str]:
    return {name: _column_type(ddl) for name, ddl in _COLUMN_DDL.items()}


class _FakeResult:
    def __init__(self, rows: list | None = None) -> None:
        self.result_rows = rows or []


class _FakeClient:
    """Spy client: records inserts/commands; serves a seeded column shape."""

    def __init__(self, columns: dict[str, str] | None = None) -> None:
        self.columns = dict(columns if columns is not None else _expected_columns())
        self.commands: list[str] = []
        self.inserts: list[tuple[str, list, dict]] = []
        self.insert_calls = 0
        self.insert_error: Exception | None = None
        self.insert_gate: asyncio.Event | None = None
        self.close_hangs = False

    async def command(self, sql: str, **_kwargs: object) -> None:
        self.commands.append(sql)
        # Simulate ADD COLUMN so a re-ensure sees the fixed shape.
        match = re.search(r"ADD COLUMN IF NOT EXISTS (\w+) (.+)$", sql)
        if match:
            self.columns[match.group(1)] = _column_type(match.group(2).strip())

    async def query(self, sql: str, parameters: dict | None = None) -> _FakeResult:
        if "system.columns" in sql:
            return _FakeResult(list(self.columns.items()))
        if "SHOW CREATE" in sql:
            return _FakeResult([("CREATE TABLE audit_logs (...)",)])
        return _FakeResult([])

    async def insert(self, table: str, data: list, column_names: list | None = None) -> None:
        self.insert_calls += 1
        if self.insert_gate is not None:
            await self.insert_gate.wait()
        if self.insert_error is not None:
            raise self.insert_error
        self.inserts.append((table, data, {"column_names": column_names}))

    async def close(self) -> None:
        if self.close_hangs:
            await asyncio.sleep(60)


def _writer(
    tmp_path: Path, fake: _FakeClient, *, clock: list[float] | None = None
) -> ClickHouseAuditWriter:
    writer = ClickHouseAuditWriter(
        url="http://clickhouse:8123",
        database="gateway",
        spool_path=tmp_path / "spool.jsonl",
    )
    writer._client = fake  # type: ignore[assignment]
    writer._schema_ready = True
    if clock is not None:
        writer._breaker.clock = lambda: clock[0]
    return writer


def _metric(name: str) -> float:
    value = registry.get_sample_value(name)
    return float(value) if value is not None else 0.0


async def _insert(writer: ClickHouseAuditWriter, operation: str = "tool_call") -> None:
    await writer.insert(
        actor_type="agent",
        actor_id="7",
        actor_name="resilience-agent",
        operation=operation,
        details={"tool": "echo"},
    )


# -- schema drift ---------------------------------------------------------------


def test_clean_schema_reports_no_drift(tmp_path: Path) -> None:
    writer = _writer(tmp_path, _FakeClient())
    writer._schema_ready = False
    issues = asyncio.run(writer._ensure_schema())
    assert issues == []
    assert writer.schema_drift == []
    assert writer._drift_blocking is False
    assert _metric("gateway_audit_schema_drift_issues") == 0


def test_type_mismatch_detected_and_writes_spool(tmp_path: Path) -> None:
    columns = _expected_columns()
    columns["duration_ms"] = "String"
    fake = _FakeClient(columns)
    writer = _writer(tmp_path, fake)
    writer._schema_ready = False

    issues = asyncio.run(writer._ensure_schema())
    assert any(i.startswith("type_mismatch:duration_ms") for i in issues)
    assert writer.schema_drift == issues
    assert writer._drift_blocking is True
    assert _metric("gateway_audit_schema_drift_issues") == len(issues)

    asyncio.run(_insert(writer))
    # Writes spool without ever attempting the doomed insert.
    assert fake.insert_calls == 0
    assert writer._spool.size() == 1


def test_missing_column_is_added_and_reported(tmp_path: Path) -> None:
    columns = _expected_columns()
    del columns["details"]
    fake = _FakeClient(columns)
    writer = _writer(tmp_path, fake)
    writer._schema_ready = False

    issues = asyncio.run(writer._ensure_schema())
    assert "missing_column:details" in issues
    assert any("ADD COLUMN IF NOT EXISTS details" in c for c in fake.commands)
    assert "details" in fake.columns
    # Auto-fixed missing columns do not block writes.
    assert writer._drift_blocking is False

    asyncio.run(_insert(writer))
    assert fake.insert_calls == 1


def test_extra_column_reported_but_not_blocking(tmp_path: Path) -> None:
    columns = _expected_columns()
    columns["operator_extra"] = "String"
    fake = _FakeClient(columns)
    writer = _writer(tmp_path, fake)
    writer._schema_ready = False

    issues = asyncio.run(writer._ensure_schema())
    assert "extra_column:operator_extra" in issues
    assert writer._drift_blocking is False

    asyncio.run(_insert(writer))
    assert fake.insert_calls == 1


def test_clean_reensure_clears_drift(tmp_path: Path) -> None:
    columns = _expected_columns()
    columns["duration_ms"] = "String"
    fake = _FakeClient(columns)
    writer = _writer(tmp_path, fake)
    writer._schema_ready = False
    asyncio.run(writer._ensure_schema())
    assert writer._drift_blocking is True

    # Operator fixes the column; the next ensure comes back clean.
    fake.columns["duration_ms"] = "Nullable(Int32)"
    writer._schema_ready = False
    issues = asyncio.run(writer._ensure_schema())
    assert issues == []
    assert writer._drift_blocking is False
    assert _metric("gateway_audit_schema_drift_issues") == 0


# -- circuit breaker ------------------------------------------------------------


def test_breaker_fast_fails_then_recovers_via_probe(tmp_path: Path) -> None:
    clock = [1000.0]
    fake = _FakeClient()
    fake.insert_error = TimeoutError("clickhouse hung")
    writer = _writer(tmp_path, fake, clock=clock)
    breaker_before = _metric("gateway_audit_breaker_spooled_total")

    async def main() -> None:
        await _insert(writer)  # attempts, fails, spools, stamps breaker
        assert fake.insert_calls == 1
        assert writer._spool.size() == 1

        await _insert(writer)  # breaker open: spools, no attempt
        assert fake.insert_calls == 1
        assert writer._spool.size() == 2

        clock[0] += 10  # still inside the 30s window
        await _insert(writer)
        assert fake.insert_calls == 1
        assert writer._spool.size() == 3

        fake.insert_error = None
        clock[0] += 21  # window expired: half-open probe attempts and lands
        await _insert(writer)
        assert fake.insert_calls == 2
        assert len(fake.inserts) == 1
        assert writer._spool.size() == 3

        await _insert(writer)  # probe success cleared the breaker
        assert fake.insert_calls == 3
        assert len(fake.inserts) == 2

    asyncio.run(main())
    assert _metric("gateway_audit_breaker_spooled_total") - breaker_before == 2


def test_failed_probe_reopens_breaker(tmp_path: Path) -> None:
    clock = [1000.0]
    fake = _FakeClient()
    fake.insert_error = TimeoutError("still down")
    writer = _writer(tmp_path, fake, clock=clock)

    async def main() -> None:
        await _insert(writer)
        assert fake.insert_calls == 1

        clock[0] += 31  # probe allowed, fails again, window restarts
        await _insert(writer)
        assert fake.insert_calls == 2
        assert writer._spool.size() == 2

        await _insert(writer)  # fast-fail again, no third attempt
        assert fake.insert_calls == 2
        assert writer._spool.size() == 3

    asyncio.run(main())


def test_half_open_allows_only_one_probe(tmp_path: Path) -> None:
    clock = [1000.0]
    fake = _FakeClient()
    fake.insert_error = TimeoutError("down")
    writer = _writer(tmp_path, fake, clock=clock)

    async def main() -> None:
        await _insert(writer)  # stamp the breaker
        assert fake.insert_calls == 1

        clock[0] += 31
        fake.insert_error = None
        fake.insert_gate = asyncio.Event()  # probe blocks inside insert
        probe = asyncio.create_task(_insert(writer))
        for _ in range(100):  # let the probe reach the fake client
            if fake.insert_calls == 2:
                break
            await asyncio.sleep(0.01)
        assert fake.insert_calls == 2

        # Concurrent caller: probe in flight -> spool, no second attempt.
        await _insert(writer)
        assert fake.insert_calls == 2
        assert writer._spool.size() == 2

        assert fake.insert_gate is not None
        fake.insert_gate.set()
        await probe
        assert len(fake.inserts) == 1

    asyncio.run(main())


def test_cancellation_does_not_stamp_breaker(tmp_path: Path) -> None:
    fake = _FakeClient()
    fake.insert_gate = asyncio.Event()  # insert blocks until released
    writer = _writer(tmp_path, fake, clock=[1000.0])

    async def main() -> None:
        task = asyncio.create_task(_insert(writer))
        for _ in range(100):  # let the insert reach the fake client
            if fake.insert_calls == 1:
                break
            await asyncio.sleep(0.01)
        assert fake.insert_calls == 1
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        # Caller cancellation is not a ClickHouse failure: no breaker stamp
        # (the fail-open spool in insert's except path still buffers the row).
        assert writer._breaker.has_failure is False
        assert writer._breaker.probe_in_flight is False

    asyncio.run(main())


# -- bounded close ----------------------------------------------------------------


def test_close_is_bounded_when_client_hangs(tmp_path: Path) -> None:
    fake = _FakeClient()
    fake.close_hangs = True
    writer = _writer(tmp_path, fake)
    writer._close_timeout = 0.1

    started = time.monotonic()
    asyncio.run(writer.close())
    assert time.monotonic() - started < 5
    assert writer._client is None


# -- coalescing insert (Task 15b) -------------------------------------------------


async def _wait_until(predicate, timeout_s: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not met within timeout")


def test_concurrent_inserts_coalesce_into_one_batch(tmp_path: Path, monkeypatch) -> None:
    import mcp_gateway.audit.flusher as flusher_module

    # Widen the window so the proof is scheduling-independent.
    monkeypatch.setattr(flusher_module, "_BATCH_WINDOW_SECONDS", 0.5)
    fake = _FakeClient()
    writer = _writer(tmp_path, fake)

    async def main() -> None:
        await asyncio.gather(*[_insert(writer) for _ in range(100)])

    asyncio.run(main())
    assert fake.insert_calls == 1
    assert len(fake.inserts[0][1]) == 100
    assert writer._spool.size() == 0


def test_coalescing_respects_batch_cap(tmp_path: Path, monkeypatch) -> None:
    import mcp_gateway.audit.flusher as flusher_module

    monkeypatch.setattr(flusher_module, "_BATCH_WINDOW_SECONDS", 0.5)
    fake = _FakeClient()
    writer = _writer(tmp_path, fake)

    async def main() -> None:
        await asyncio.gather(*[_insert(writer) for _ in range(300)])

    asyncio.run(main())
    assert fake.insert_calls == 2  # ceil(300 / 250)
    assert sum(len(data) for _table, data, _kw in fake.inserts) == 300
    assert writer._spool.size() == 0


def test_batch_failure_spools_all_rows(tmp_path: Path, monkeypatch) -> None:
    import mcp_gateway.audit.flusher as flusher_module

    monkeypatch.setattr(flusher_module, "_BATCH_WINDOW_SECONDS", 0.5)
    fake = _FakeClient()
    fake.insert_error = TimeoutError("clickhouse hung")
    writer = _writer(tmp_path, fake)

    async def main() -> None:
        # Every awaiter returns normally (fail-open): spooling counts handled.
        await asyncio.gather(*[_insert(writer) for _ in range(10)])

    asyncio.run(main())
    assert fake.insert_calls == 1
    assert writer._spool.size() == 10


def test_cancellation_does_not_strand_row(tmp_path: Path) -> None:
    fake = _FakeClient()
    fake.insert_gate = asyncio.Event()  # batch attempt blocks at the gate
    writer = _writer(tmp_path, fake)

    async def main() -> None:
        task = asyncio.create_task(_insert(writer))
        await _wait_until(lambda: fake.insert_calls == 1)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        # The caller is gone, but the flusher still owns the row: release
        # the gate and it lands in ClickHouse, not stranded in the queue.
        assert fake.insert_gate is not None
        fake.insert_gate.set()
        await _wait_until(lambda: len(fake.inserts) == 1)
        assert len(fake.inserts[0][1]) == 1
        assert writer._spool.size() == 0

    asyncio.run(main())


def test_close_flushes_pending_rows(tmp_path: Path) -> None:
    fake = _FakeClient()
    fake.insert_gate = asyncio.Event()
    writer = _writer(tmp_path, fake)

    async def main() -> None:
        task = asyncio.create_task(_insert(writer))
        await _wait_until(lambda: fake.insert_calls == 1)
        close_task = asyncio.create_task(writer.close())
        await asyncio.sleep(0.05)  # close is now draining the pending batch
        assert fake.insert_gate is not None
        fake.insert_gate.set()
        await close_task
        await task  # resolved by the flushed batch, not left hanging
        assert len(fake.inserts) == 1
        assert writer._spool.size() == 0

    asyncio.run(main())


def test_close_spools_leftovers_after_flush_timeout(tmp_path: Path) -> None:
    fake = _FakeClient()
    fake.insert_gate = asyncio.Event()  # never released: insert hangs
    writer = _writer(tmp_path, fake)
    writer._flush_timeout = 0.3

    async def main() -> None:
        task = asyncio.create_task(_insert(writer))
        await _wait_until(lambda: fake.insert_calls == 1)
        started = time.monotonic()
        await writer.close()
        assert time.monotonic() - started < 5
        # Leftover spooled by close; the awaiting caller unblocks normally.
        assert writer._spool.size() == 1
        await asyncio.wait_for(task, timeout=2)

    asyncio.run(main())


# -- flusher resilience (Task 15b fix round 1) ------------------------------------


def test_flusher_survives_collect_failure_and_continues(tmp_path: Path) -> None:
    fake = _FakeClient()
    writer = _writer(tmp_path, fake)
    orig_collect = writer._flusher._collect_batch
    state = {"raised": False}

    async def flaky_collect() -> list:
        batch = await orig_collect()
        if not state["raised"]:
            state["raised"] = True
            raise RuntimeError("collect boom")
        return batch

    writer._flusher._collect_batch = flaky_collect  # type: ignore[method-assign]

    async def main() -> None:
        # Collect took the row, then blew up: the loop handler spools it
        # (no CH attempt) and resolves the caller instead of hanging.
        await _insert(writer)
        assert writer._spool.size() == 1
        assert fake.insert_calls == 0
        # Loop continues: the next insert is served normally into ClickHouse.
        await _insert(writer)
        assert len(fake.inserts) == 1
        assert writer._spool.size() == 1

    asyncio.run(main())


def test_partial_batch_spool_failure_never_double_spools(tmp_path: Path, monkeypatch) -> None:
    import mcp_gateway.audit.flusher as flusher_module

    monkeypatch.setattr(flusher_module, "_BATCH_WINDOW_SECONDS", 0.5)
    fake = _FakeClient()
    fake.insert_error = TimeoutError("clickhouse hung")
    writer = _writer(tmp_path, fake)
    orig_spool_row = writer._spool_row
    calls = {"n": 0}

    def flaky_spool_row(row: dict, operation: str, started: float) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("spool boom")
        orig_spool_row(row, operation, started)

    writer._spool_row = flaky_spool_row  # type: ignore[method-assign]

    async def main() -> None:
        await asyncio.gather(*[_insert(writer) for _ in range(3)])

    asyncio.run(main())
    # Batch attempt failed → per-row spool: row 2's spool blew up (counted
    # failed, resolved), rows 1 and 3 spooled exactly once — no duplicates,
    # and exactly one spool attempt per row (never a handler retry).
    spool_ids = [
        json.loads(line)["id"]
        for line in Path(writer._spool._path).read_text().splitlines()
        if line.strip()
    ]
    assert len(spool_ids) == 2
    assert len(set(spool_ids)) == 2
    assert calls["n"] == 3


def test_close_completes_with_dead_flusher(tmp_path: Path) -> None:
    fake = _FakeClient()
    writer = _writer(tmp_path, fake)
    writer._flush_timeout = 0.3

    async def _boom() -> None:
        raise RuntimeError("flusher died")

    async def main() -> None:
        writer._flusher.start()
        assert writer._flusher._queue is not None and writer._flusher._idle_event is not None
        row = ClickHouseAuditWriter._build_row(
            actor_type="agent",
            actor_id="7",
            actor_name="dead-flusher-agent",
            operation="tool_call",
            status="ok",
            reason=None,
            details={"tool": "echo"},
            workspace_id=None,
            ip=None,
            user_agent=None,
        )
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        writer._flusher._pending += 1
        writer._flusher._idle_event.clear()
        writer._flusher._queue.put_nowait((row, "tool_call", time.monotonic(), future))
        # Replace the live flusher with a dead task carrying a stored
        # exception (the reviewer's close-cascade scenario).
        real = writer._flusher._flusher_task
        assert real is not None
        real.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await real
        boom = asyncio.create_task(_boom())
        await asyncio.sleep(0.02)
        assert boom.done()
        writer._flusher._flusher_task = boom
        # close() must not raise: the idle wait times out, the stored
        # exception is caught, the leftover is spooled, client closes.
        await writer.close()
        assert future.done()
        assert writer._spool.size() == 1
        assert writer._client is None

    asyncio.run(main())

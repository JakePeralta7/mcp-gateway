"""Isolated checks for AuditFlusher: coalescing, fast-fail and drain."""

from __future__ import annotations

import asyncio
import time

from mcp_gateway.audit.breaker import AuditCircuitBreaker
from mcp_gateway.audit.flusher import AuditFlusher


class _Host:
    """Minimal AuditFlusherHost: records inserts/spools, no writer needed."""

    def __init__(self) -> None:
        self._breaker = AuditCircuitBreaker()
        self._closed = False
        self._drift_blocking = False
        self._flush_timeout = 1.0
        self.spooled: list[dict] = []
        self.inserts: list[list[dict]] = []
        self.insert_error: Exception | None = None
        self.insert_gate: asyncio.Event | None = None
        self.insert_started = asyncio.Event()
        self.invalidated = 0

    def _spool_row(self, row: dict, operation: str, started: float) -> None:
        self.spooled.append(row)

    async def _do_insert_batch(self, rows: list[dict]) -> None:
        self.insert_started.set()
        if self.insert_gate is not None:
            await self.insert_gate.wait()
        if self.insert_error is not None:
            self._breaker.stamp_failure()
            raise self.insert_error
        self._breaker.note_success()
        self.inserts.append(rows)

    def _is_missing_database(self, exc: Exception) -> bool:
        return "missing" in str(exc)

    async def _invalidate_client(self) -> None:
        self.invalidated += 1


def _row(n: int) -> dict:
    return {"id": f"row-{n}"}


async def _insert(flusher: AuditFlusher, n: int = 0) -> None:
    await flusher.enqueue(_row(n), "tool_call", time.perf_counter())


def test_enqueue_coalesces_concurrent_rows(monkeypatch) -> None:
    import mcp_gateway.audit.flusher as flusher_module

    monkeypatch.setattr(flusher_module, "_BATCH_WINDOW_SECONDS", 0.2)
    host = _Host()
    flusher = AuditFlusher(host)

    async def main() -> None:
        await asyncio.gather(*(_insert(flusher, n) for n in range(3)))

    asyncio.run(main())
    assert len(host.inserts) == 1
    assert len(host.inserts[0]) == 3
    assert host.spooled == []


def test_open_breaker_spools_without_insert() -> None:
    host = _Host()
    host._breaker.stamp_failure()
    flusher = AuditFlusher(host)
    asyncio.run(_insert(flusher))
    assert host.inserts == []
    assert len(host.spooled) == 1


def test_drift_blocking_spools_without_insert() -> None:
    host = _Host()
    host._drift_blocking = True
    flusher = AuditFlusher(host)
    asyncio.run(_insert(flusher))
    assert host.inserts == []
    assert len(host.spooled) == 1


def test_half_open_probe_after_breaker_window() -> None:
    clock = [0.0]
    host = _Host()
    host._breaker.clock = lambda: clock[0]
    host._breaker.stamp_failure()
    flusher = AuditFlusher(host)

    async def main() -> None:
        await _insert(flusher, 1)  # inside the window: fast-fail to spool
        clock[0] += host._breaker.window_seconds + 1
        await _insert(flusher, 2)  # window expired: single half-open probe

    asyncio.run(main())
    assert len(host.spooled) == 1
    assert len(host.inserts) == 1
    assert host._breaker.has_failure is False


def test_batch_failure_spools_every_row() -> None:
    host = _Host()
    host.insert_error = TimeoutError("clickhouse hung")
    flusher = AuditFlusher(host)

    async def main() -> None:
        await asyncio.gather(_insert(flusher, 1), _insert(flusher, 2))

    asyncio.run(main())
    assert host.inserts == []
    assert len(host.spooled) == 2
    assert host._breaker.has_failure is True


def test_missing_database_invalidates_client_on_batch_failure() -> None:
    host = _Host()
    host.insert_error = RuntimeError("missing database")
    flusher = AuditFlusher(host)

    async def main() -> None:
        await _insert(flusher)

    asyncio.run(main())
    assert host.invalidated == 1


def test_flusher_survives_collect_failure_and_continues() -> None:
    host = _Host()
    flusher = AuditFlusher(host)
    orig_collect = flusher._collect_batch
    state = {"raised": False}

    async def flaky_collect() -> list:
        batch = await orig_collect()
        if not state["raised"]:
            state["raised"] = True
            raise RuntimeError("collect boom")
        return batch

    flusher._collect_batch = flaky_collect  # type: ignore[method-assign]

    async def main() -> None:
        await _insert(flusher, 1)
        await _insert(flusher, 2)

    asyncio.run(main())
    assert len(host.spooled) == 1
    assert len(host.inserts) == 1


def test_drain_spools_leftovers_when_flusher_stuck() -> None:
    host = _Host()
    host._flush_timeout = 0.05
    host.insert_gate = asyncio.Event()
    flusher = AuditFlusher(host)

    async def main() -> None:
        task = asyncio.create_task(_insert(flusher))
        await asyncio.wait_for(host.insert_started.wait(), timeout=1)
        await flusher.drain()
        await asyncio.wait_for(task, timeout=1)

    asyncio.run(main())
    assert len(host.spooled) == 1


def test_start_is_noop_when_writer_closed() -> None:
    host = _Host()
    host._closed = True
    flusher = AuditFlusher(host)
    flusher.start()
    assert flusher._flusher_task is None

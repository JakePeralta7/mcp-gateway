"""Coalescing flusher for the ClickHouse audit writer.

Owns the insert queue, batch collection and the background flusher task
that turns queued audit rows into batched ClickHouse inserts, spooling
per row on failure. ``ClickHouseAuditWriter`` keeps composition: it builds
rows, owns clients/spool/schema and delegates only this batching state
machine.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Protocol

from mcp_gateway.audit.breaker import AuditCircuitBreaker
from mcp_gateway.metrics import record_audit_breaker_spooled, record_audit_write

logger = logging.getLogger(__name__)

# Coalescing-insert batching: the flusher waits at most this long for more
# rows after the first queued row, and never sends more than this many rows
# per ClickHouse insert. 50ms keeps the added request-path latency
# negligible while collapsing concurrent audit bursts (the common case:
# many handlers finishing at once) into single-digit inserts.
_BATCH_WINDOW_SECONDS = 0.05
_BATCH_MAX_ROWS = 250

# One coalescing-queue entry: (built row, operation, insert() entry time,
# future resolved once the row is in ClickHouse or spooled).
_QueueItem = tuple[dict, str, float, "asyncio.Future[None]"]


class AuditFlusherHost(Protocol):
    """The writer surface the flusher state machine drives.

    Declared structurally so the flusher stays testable with a minimal fake
    host and never imports the writer module.
    """

    @property
    def _breaker(self) -> AuditCircuitBreaker: ...

    @property
    def _closed(self) -> bool: ...

    @property
    def _drift_blocking(self) -> bool: ...

    @property
    def _flush_timeout(self) -> float: ...

    def _spool_row(self, row: dict, operation: str, started: float) -> None: ...

    async def _do_insert_batch(self, rows: list[dict]) -> None: ...

    def _is_missing_database(self, exc: Exception) -> bool: ...

    async def _invalidate_client(self) -> None: ...


class AuditFlusher:
    """Owns the coalescing insert queue and its background flusher task."""

    def __init__(self, host: AuditFlusherHost) -> None:
        self._host = host
        self._queue: asyncio.Queue[_QueueItem] | None = None
        self._flusher_task: asyncio.Task[None] | None = None
        self._idle_event: asyncio.Event | None = None
        self._pending = 0
        self._current_batch: list[_QueueItem] = []

    def start(self) -> None:
        """Start the coalescing flusher task if not already running."""
        if self._host._closed:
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

    async def enqueue(self, row: dict, operation: str, started: float) -> None:
        """Queue one built row and await its batch outcome (shielded).

        The future resolves only once the row is in ClickHouse or in the
        spool, so the writer's durable-before-return contract is preserved.
        """
        self.start()
        if self._queue is None:
            raise RuntimeError("audit queue is not initialized")
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._pending += 1
        if self._idle_event is not None:
            self._idle_event.clear()
        self._queue.put_nowait((row, operation, started, future))
        await asyncio.shield(future)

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
            self._host._spool_row(item[0], item[1], item[2])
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
        if self._host._drift_blocking or self._host._breaker.is_open():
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
        if self._host._drift_blocking:
            for idx, item in enumerate(batch):
                self._spool_and_resolve(item, handled, idx)
            return
        if self._host._breaker.is_open():
            for idx, item in enumerate(batch):
                record_audit_breaker_spooled()
                self._spool_and_resolve(item, handled, idx)
            return
        # Half-open: this batch is the single probe (the flusher is the only
        # task that can be here, and the flag is set with no intervening
        # await, so concurrent inserts keep fast-failing to the spool).
        probing = self._host._breaker.begin_probe()
        try:
            await self._host._do_insert_batch([row for row, _op, _started, _f in batch])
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
            if self._host._is_missing_database(exc):
                await self._host._invalidate_client()
            for idx, item in enumerate(batch):
                self._spool_and_resolve(item, handled, idx)
        else:
            for idx, item in enumerate(batch):
                record_audit_write("ok", time.perf_counter() - item[2])
                handled.add(idx)
                self._resolve_item(item)
        finally:
            if probing:
                self._host._breaker.end_probe()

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

    async def drain(self) -> None:
        """Bounded shutdown drain of the coalescing queue.

        Lets the flusher finish queued batches within ``_flush_timeout``
        overall; on timeout the flusher is cancelled and every leftover
        (queued rows plus the in-flight batch) is spooled here, resolving
        their futures so no ``insert()`` caller hangs and no row is lost.
        """
        if self._queue is None or self._idle_event is None:
            return
        try:
            await asyncio.wait_for(self._idle_event.wait(), timeout=self._host._flush_timeout)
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
                self._host._spool_row(item[0], item[1], item[2])
            except Exception:
                logger.exception("clickhouse_audit_shutdown_spool_failed")
                record_audit_write("failed", time.perf_counter() - item[2])
            self._resolve_item(item)

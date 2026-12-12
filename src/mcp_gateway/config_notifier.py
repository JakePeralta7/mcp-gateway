"""Cross-replica change listeners backed by Postgres NOTIFY + poll fallback.

Mirrors the HITL approval notifier, but adds the HA guarantees the config and
catalog snapshots need:

* the dedicated LISTEN connection is re-established with exponential backoff;
* a periodic read of the singleton revision row converges the snapshot even if
  a notification was lost while disconnected;
* listener health and reconnect attempts are exported as Prometheus metrics.

NOTIFY provides low latency; polling provides correctness. Callbacks receive
the global revision and must ignore anything they have already applied.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import text

from mcp_gateway.db.revisioned import REVISIONED_RESOURCES
from mcp_gateway.metrics import record_notifier_reconnect, set_notifier_healthy

logger = logging.getLogger(__name__)


class ResourceNotifier:
    def __init__(
        self,
        channel: str,
        label: str,
        revision_sql: str,
        *,
        poll_interval: float = 30.0,
        health_interval: float = 5.0,
    ) -> None:
        self._channel = channel
        self._label = label
        self._revision_sql = revision_sql
        self._poll_interval = poll_interval
        self._health_interval = health_interval
        self._engine: Any = None
        self._owns_engine = False
        self._connection: Any = None
        self._raw_driver: Any = None
        self._started = False
        self._stopping = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._callbacks: list[Callable[[int], Awaitable[None]]] = []
        self._listen_task: asyncio.Task[None] | None = None
        self._poll_task: asyncio.Task[None] | None = None
        # Per-callback dispatch coalescing: at most one in-flight dispatch
        # task per callback. Revisions arriving while it runs are folded
        # into a single pending (latest) revision for one follow-up run.
        self._dispatch_tasks: dict[Callable[[int], Awaitable[None]], asyncio.Task[None]] = {}
        self._pending_revisions: dict[Callable[[int], Awaitable[None]], int] = {}

    def subscribe(self, callback: Callable[[int], Awaitable[None]]) -> None:
        if callback not in self._callbacks:
            self._callbacks.append(callback)

    def unsubscribe(self, callback: Callable[[int], Awaitable[None]]) -> None:
        if callback in self._callbacks:
            self._callbacks.remove(callback)
        self._pending_revisions.pop(callback, None)

    async def start(self, engine: Any) -> None:
        if self._started:
            return
        # LISTEN isolation: the held LISTEN connection (plus short-lived
        # poll connections) must not drain the main engine's pool, so run
        # on a dedicated NullPool engine derived from the given one. The
        # public API is unchanged; the dedicated engine is disposed in stop().
        from mcp_gateway.db.session import make_listen_engine

        listen_engine = make_listen_engine(engine)
        self._owns_engine = listen_engine is not None
        self._engine = listen_engine if listen_engine is not None else engine
        self._loop = asyncio.get_running_loop()
        self._stopping = False
        self._started = True
        set_notifier_healthy(self._channel, False)
        self._listen_task = asyncio.create_task(self._listen_loop())
        self._poll_task = asyncio.create_task(self._poll_loop())
        logger.info("Started %s change listener (channel %s)", self._label, self._channel)

    async def stop(self) -> None:
        if not self._started:
            return
        self._stopping = True
        self._started = False
        for task in (self._listen_task, self._poll_task):
            if task is None:
                continue
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - shutting down
                pass
        dispatch_tasks = [
            task
            for task in self._dispatch_tasks.values()
            if task is not asyncio.current_task()
        ]
        for task in dispatch_tasks:
            task.cancel()
        if dispatch_tasks:
            await asyncio.gather(*dispatch_tasks, return_exceptions=True)
        self._dispatch_tasks.clear()
        self._pending_revisions.clear()
        self._listen_task = None
        self._poll_task = None
        if self._raw_driver is not None:
            try:
                await self._raw_driver.remove_listener(self._channel, self._on_notification)
            except Exception:  # noqa: BLE001 - shutting down
                logger.debug("Failed to remove %s listener", self._label, exc_info=True)
        await self._close_connection()
        set_notifier_healthy(self._channel, False)
        if self._owns_engine and self._engine is not None:
            try:
                await self._engine.dispose()
            except Exception:  # noqa: BLE001 - shutting down
                logger.debug("Failed to dispose %s listen engine", self._label, exc_info=True)
            self._engine = None
            self._owns_engine = False

    # -- listener lifecycle ------------------------------------------------

    async def _listen_loop(self) -> None:
        backoff = 1.0
        while not self._stopping:
            try:
                await self._open_listener()
                # Catch up on anything that changed before LISTEN was active.
                await self._poll_once()
                backoff = 1.0
                while not self._stopping:
                    await asyncio.sleep(self._health_interval)
                    # asyncpg does not surface a dead LISTEN connection to the
                    # consumer. A cheap round-trip detects it so we reconnect.
                    await self._connection.execute(text("SELECT 1"))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - fail open and try again
                logger.warning(
                    "%s listener disconnected; reconnecting in %.1fs",
                    self._label,
                    backoff,
                    exc_info=True,
                )
                record_notifier_reconnect(self._channel)
                set_notifier_healthy(self._channel, False)
                await self._close_connection()
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    async def _open_listener(self) -> None:
        if self._engine is None:
            raise RuntimeError("listener engine is not configured")
        connection = await self._engine.connect()
        try:
            raw = await connection.get_raw_connection()
            driver = raw.driver_connection
            await driver.add_listener(self._channel, self._on_notification)
        except Exception:
            await connection.close()
            raise
        self._connection = connection
        self._raw_driver = driver
        set_notifier_healthy(self._channel, True)
        logger.info("Listening for %s changes on %s", self._label, self._channel)

    async def _close_connection(self) -> None:
        connection = self._connection
        self._connection = None
        self._raw_driver = None
        if connection is not None:
            try:
                await connection.close()
            except Exception:  # noqa: BLE001 - listener close is best-effort during shutdown
                logger.debug("Failed to close %s listener connection", self._label, exc_info=True)

    # -- polling fallback --------------------------------------------------

    async def _poll_loop(self) -> None:
        while not self._stopping:
            await asyncio.sleep(self._poll_interval)
            try:
                await self._poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - next tick will retry
                logger.warning("Failed to poll %s revision", self._label, exc_info=True)

    async def _poll_once(self) -> None:
        if self._engine is None:
            raise RuntimeError("listener engine is not configured")
        async with self._engine.connect() as connection:
            revision = (await connection.execute(text(self._revision_sql))).scalar()
        if isinstance(revision, int):
            self._dispatch_revision(revision)

    # -- notification handling --------------------------------------------

    def _dispatch_revision(self, revision: int) -> None:
        loop = self._loop
        if loop is None or loop.is_closed() or not self._callbacks:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:  # listener callback runs on the driver thread
            running = None
        for callback in list(self._callbacks):
            if loop.is_running() and running is loop:
                self._enqueue_dispatch(callback, revision)
            else:
                loop.call_soon_threadsafe(self._enqueue_dispatch, callback, revision)

    def _enqueue_dispatch(
        self, callback: Callable[[int], Awaitable[None]], revision: int
    ) -> None:
        """Start a dispatch for ``callback`` or fold ``revision`` into the pending one.

        Only ever called on the event-loop thread (directly, or via
        ``call_soon_threadsafe`` from the driver thread), so the
        in-flight/pending bookkeeping needs no locking.
        """
        task = self._dispatch_tasks.get(callback)
        if task is not None and not task.done():
            pending = self._pending_revisions.get(callback)
            if pending is None or revision > pending:
                self._pending_revisions[callback] = revision
            return
        self._dispatch_tasks[callback] = asyncio.create_task(
            self._run_dispatch(callback, revision)
        )

    async def _run_dispatch(
        self, callback: Callable[[int], Awaitable[None]], revision: int
    ) -> None:
        try:
            while True:
                try:
                    await callback(revision)
                except Exception:  # noqa: BLE001 - one failing callback must not stop delivery
                    logger.exception("%s change callback failed", self._label)
                # No await between popping the pending revision and the
                # follow-up decision, so no enqueue can slip in between.
                pending = self._pending_revisions.pop(callback, None)
                if pending is None or callback not in self._callbacks:
                    return
                revision = pending
        finally:
            if self._dispatch_tasks.get(callback) is asyncio.current_task():
                del self._dispatch_tasks[callback]

    def _on_notification(
        self, _connection: Any, _pid: int, _channel: str, payload: str
    ) -> None:
        try:
            revision = int(payload)
        except (TypeError, ValueError):
            logger.warning("Ignoring malformed %s notification: %r", self._label, payload)
            return
        self._dispatch_revision(revision)

# Instance identity comes from the revisioned-resource registry. The store
# modules still own validation and snapshot reloads; only LISTEN/poll identity is
# derived here.
notifiers: dict[str, ResourceNotifier] = {
    spec.name: ResourceNotifier(spec.channel, spec.label, spec.revision_sql)
    for spec in REVISIONED_RESOURCES.values()
}

config_notifier = notifiers["config"]
catalog_notifier = notifiers["catalog"]
skill_catalog_notifier = notifiers["skill_catalog"]

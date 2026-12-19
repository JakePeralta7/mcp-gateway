"""Shared asyncpg LISTEN connection lifecycle.

Three notifiers (``ResourceNotifier``, ``ApprovalNotifier`` and
``GrantCacheNotifier``) each hold a long-lived Postgres LISTEN connection that
must be opened, health-checked, re-established with exponential backoff and
torn down on shutdown. This module owns exactly that lifecycle so each notifier
only supplies its channel, notification callback, post-(re)connect hook and
domain logic.

It is deliberately a top-level infrastructure module rather than part of
``db/``: it depends on ``metrics``, and the DB package must not grow an edge to
it. ``make_listen_engine`` is imported lazily inside ``ListenConnection.start``,
exactly as the notifiers did, so importing this module performs no
Settings/engine work.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import text

from mcp_gateway.metrics import record_notifier_reconnect, set_notifier_healthy

logger = logging.getLogger(__name__)


class ListenConnection:
    """One LISTEN connection: open/close, health ping and backoff reconnect.

    The owner supplies ``channel``, a ``label`` for logs, the asyncpg
    ``on_notification`` callback and an optional ``on_open`` coroutine that runs
    after every successful (re)open (poll-after-connect, waiter wakeup, cache
    re-inspection). ``start``/``stop`` manage the background reconnect task and
    a dedicated engine; ``open``/``close``/``run`` are exposed for tests and for
    owners that drive the lifecycle themselves.
    """

    def __init__(
        self,
        *,
        channel: str,
        label: str,
        on_notification: Callable[..., None],
        health_interval: float = 5.0,
        on_open: Callable[[], Awaitable[None] | None] | None = None,
        backoff_initial: float = 1.0,
        backoff_max: float = 30.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        engine_factory: Callable[[Any], Any] | None = None,
    ) -> None:
        self._channel = channel
        self._label = label
        self._on_notification = on_notification
        self._health_interval = health_interval
        self._on_open = on_open
        self._backoff_initial = backoff_initial
        self._backoff_max = backoff_max
        self._sleep = sleep
        self._engine_factory = engine_factory
        self.engine: Any = None
        self.connection: Any = None
        self.raw_driver: Any = None
        self.stopping = False
        self._owns_engine = False
        self._task: asyncio.Task[None] | None = None

    async def start(self, engine: Any, *, open_first: bool = False) -> None:
        """Resolve the dedicated engine, optionally open now, start the loop."""
        factory = self._engine_factory
        if factory is None:
            # LISTEN isolation: a held LISTEN connection must not drain the
            # main pool, so derive a dedicated NullPool engine lazily.
            from mcp_gateway.db.session import make_listen_engine

            factory = make_listen_engine
        listen_engine = factory(engine)
        self._owns_engine = listen_engine is not None
        self.engine = listen_engine if listen_engine is not None else engine
        self.stopping = False
        set_notifier_healthy(self._channel, False)
        if open_first:
            try:
                await self.open()
            except Exception:  # noqa: BLE001 - the run loop keeps retrying
                logger.warning(
                    "%s listener unavailable at startup; retrying in the background",
                    self._label,
                    exc_info=True,
                )
                await self.close()
        self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        """Cancel the loop, drop the listener, close, dispose an owned engine."""
        self.stopping = True
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - shutting down
                pass
        driver = self.raw_driver
        self.raw_driver = None
        if driver is not None:
            try:
                await driver.remove_listener(self._channel, self._on_notification)
            except Exception:  # noqa: BLE001 - best-effort on disconnect
                logger.debug("Failed to remove %s listener", self._label, exc_info=True)
        await self.close()
        set_notifier_healthy(self._channel, False)
        if self._owns_engine and self.engine is not None:
            try:
                await self.engine.dispose()
            except Exception:  # noqa: BLE001 - shutting down
                logger.debug("Failed to dispose %s listen engine", self._label, exc_info=True)
            self.engine = None
            self._owns_engine = False

    async def open(self) -> None:
        """Connect, register the listener and report health.

        A half-open connection is closed again on any failure so a failed
        attempt never leaks a pooled connection.
        """
        if self.engine is None:
            raise RuntimeError("listener engine is not configured")
        connection = await self.engine.connect()
        try:
            raw = await connection.get_raw_connection()
            driver = raw.driver_connection
            await driver.add_listener(self._channel, self._on_notification)
        except Exception:
            await connection.close()
            raise
        self.connection = connection
        self.raw_driver = driver
        set_notifier_healthy(self._channel, True)
        logger.info("Listening for %s on %s", self._label, self._channel)
        if self._on_open is not None:
            # Hooks are usually async (poll-after-connect) but some are plain
            # synchronous callbacks (waiter wakeup, cache re-inspection).
            pending = self._on_open()
            if pending is not None:
                await pending

    async def close(self) -> None:
        """Best-effort close; idempotent."""
        connection = self.connection
        self.connection = None
        self.raw_driver = None
        if connection is None:
            return
        try:
            await connection.close()
        except Exception:  # noqa: BLE001 - best-effort during shutdown/reconnect
            logger.debug("Failed to close %s listener connection", self._label, exc_info=True)

    async def run(self) -> None:
        """Keep the connection alive, reconnecting with exponential backoff."""
        backoff = self._backoff_initial
        while not self.stopping:
            try:
                if self.connection is None:
                    await self.open()
                backoff = self._backoff_initial
                while not self.stopping:
                    await self._sleep(self._health_interval)
                    # asyncpg does not surface a dead LISTEN connection to the
                    # consumer. A cheap round-trip detects it so we reconnect.
                    if self.connection is None:
                        raise RuntimeError("health-check connection is not established")
                    await self.connection.execute(text("SELECT 1"))
                    # The probe autobegins a transaction; end it so the
                    # long-lived LISTEN connection stays idle instead of
                    # "idle in transaction" (which pins a snapshot and
                    # blocks vacuum on every replica, forever).
                    await self.connection.rollback()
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
                await self.close()
                await self._sleep(backoff)
                backoff = min(backoff * 2, self._backoff_max)

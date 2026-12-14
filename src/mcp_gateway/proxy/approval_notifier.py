"""Cross-replica wakeups for HITL approval decisions.

While a tool call waits for a human decision, the approver may be served by a
*different* gateway replica than the one blocked on the call. Naively polling
the ``tool_approvals`` table every second multiplies database load by the
number of in-flight approvals, which does not scale horizontally.

Instead the decision endpoints emit a Postgres ``NOTIFY`` (delivered on
commit) and every replica keeps a dedicated ``LISTEN`` connection that wakes
the matching local waiter immediately. The listener runs on a dedicated
NullPool engine (never the main pool) and is re-established with exponential
backoff when the connection drops, mirroring ``ResourceNotifier``; a health
ping detects a silently dead asyncpg connection, and each (re)connect wakes
all local waiters to re-inspect their approval rows (decisions emitted while
disconnected were missed). A periodic 1-second
fallback poll in the waiters remains as belt-and-suspenders so a dropped
notification can never strand a caller.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from typing import Any

from sqlalchemy import text

from mcp_gateway.metrics import record_notifier_reconnect, set_notifier_healthy

logger = logging.getLogger(__name__)

#: Postgres notification channel used to broadcast approval decisions.
CHANNEL = "mcp_gateway_approvals"


class ApprovalNotifier:
    """Fan out approval-decision notifications to local waiters.

    One instance is shared by the whole process: the approver endpoints emit
    the database notification, and the ``LISTEN`` task running here wakes any
    coroutine that subscribed to the same ``approval_id``.
    """

    def __init__(self, *, health_interval: float = 5.0) -> None:
        self._waiters: dict[int, set[asyncio.Event]] = {}
        self._connection: Any = None
        self._raw_driver: Any = None
        self._listener_task: asyncio.Task | None = None
        self._started = False
        self._stopping = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._engine: Any = None
        self._owns_engine = False
        self._health_interval = health_interval

    # --- waiter API ------------------------------------------------------

    def subscribe(self, approval_id: int) -> asyncio.Event:
        """Register interest in a decision for ``approval_id``."""
        event = asyncio.Event()
        self._waiters.setdefault(approval_id, set()).add(event)
        return event

    def unsubscribe(self, approval_id: int, event: asyncio.Event) -> None:
        """Drop a subscription created by :meth:`subscribe`."""
        waiters = self._waiters.get(approval_id)
        if not waiters:
            return
        waiters.discard(event)
        if not waiters:
            self._waiters.pop(approval_id, None)

    def notify_local(self, approval_id: int) -> None:
        """Wake local waiters for ``approval_id`` (used after a local commit)."""
        for event in tuple(self._waiters.get(approval_id, ())):
            event.set()

    def _wake_all_waiters(self) -> None:
        """Wake waiters for every subscribed approval (reconnect re-inspect)."""
        for approval_id in tuple(self._waiters):
            self.notify_local(approval_id)

    # --- lifecycle -------------------------------------------------------

    async def start(self, engine) -> None:
        """Open the dedicated LISTEN connection and start the reconnect loop.

        Fail-open: if the listener cannot be established immediately the
        waiters simply fall back to polling and the background loop keeps
        retrying with backoff, so a startup problem never blocks the gateway.
        The initial connection is attempted synchronously so ``start()``
        returning means the listener is (usually) already live.
        """
        if self._started:
            return
        self._loop = asyncio.get_running_loop()
        self._stopping = False
        # LISTEN isolation: run on a dedicated NullPool engine so the held
        # LISTEN connection never drains the main pool.
        from mcp_gateway.db.session import make_listen_engine

        listen_engine = make_listen_engine(engine)
        self._owns_engine = listen_engine is not None
        self._engine = listen_engine if listen_engine is not None else engine
        self._started = True
        set_notifier_healthy(CHANNEL, False)
        try:
            await self._open_listener()
        except Exception:  # noqa: BLE001 - the loop below keeps retrying
            logger.warning(
                "HITL approval listener unavailable at startup; using fallback "
                "polling and retrying in the background",
                exc_info=True,
            )
            await self._close_connection()
        self._listener_task = asyncio.create_task(self._listen_loop())
        logger.info("HITL approval listener started on channel %s", CHANNEL)

    async def stop(self) -> None:
        """Close the LISTEN connection and drop the listener."""
        self._started = False
        self._stopping = True
        if self._listener_task is not None:
            self._listener_task.cancel()
            try:
                await self._listener_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - shutting down
                pass
            self._listener_task = None
        driver = self._raw_driver
        self._raw_driver = None
        if driver is not None:
            try:
                await driver.remove_listener(CHANNEL, self._on_notification)
            except Exception:  # noqa: BLE001 - listener cleanup is best-effort on disconnect
                pass
        await self._close_connection()
        set_notifier_healthy(CHANNEL, False)
        if self._owns_engine and self._engine is not None:
            try:
                await self._engine.dispose()
            except Exception:  # noqa: BLE001 - shutting down
                logger.debug("Failed to dispose approval listen engine", exc_info=True)
            self._engine = None
            self._owns_engine = False
        self._waiters.clear()

    async def _listen_loop(self) -> None:
        """Keep the LISTEN connection alive, reconnecting with backoff.

        Mirrors ``ResourceNotifier``: asyncpg does not surface a dead LISTEN
        connection, so a cheap round-trip every ``health_interval`` detects
        the drop and triggers a reconnect (1s → 30s backoff).
        """
        backoff = 1.0
        while not self._stopping:
            try:
                if self._connection is None:
                    await self._open_listener()
                backoff = 1.0
                while not self._stopping:
                    await asyncio.sleep(self._health_interval)
                    if self._connection is None:
                        raise RuntimeError("health-check connection is not established")
                    await self._connection.execute(text("SELECT 1"))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - fail open and try again
                logger.warning(
                    "HITL approval listener disconnected; reconnecting in %.1fs",
                    backoff,
                    exc_info=True,
                )
                record_notifier_reconnect(CHANNEL)
                set_notifier_healthy(CHANNEL, False)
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
            await driver.add_listener(CHANNEL, self._on_notification)
        except Exception:
            await connection.close()
            raise
        self._connection = connection
        self._raw_driver = driver
        set_notifier_healthy(CHANNEL, True)
        logger.info("Listening for HITL approval decisions on %s", CHANNEL)
        # Re-inspect on (re)connect, mirroring ResourceNotifier poll-after-open:
        # decisions emitted while disconnected were missed, so wake every
        # local waiter to re-read its approval row now instead of waiting
        # out the gatekeeper 1s fallback poll.
        self._wake_all_waiters()

    async def _close_connection(self) -> None:
        connection = self._connection
        self._connection = None
        if connection is not None:
            try:
                await connection.close()
            except Exception:  # noqa: BLE001 - connection close is best-effort on disconnect
                pass

    # --- notification handling ------------------------------------------

    def _on_notification(
        self,
        _connection: object,
        _pid: int,
        _channel: str,
        payload: str,
    ) -> None:
        """Asyncpg listener callback (runs on the listener connection)."""
        try:
            approval_id = int(payload)
        except (TypeError, ValueError):
            logger.warning("Ignoring malformed approval notification %r", payload)
            return
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self.notify_local(approval_id)
        else:  # pragma: no cover - listener runs on the owning loop
            loop.call_soon_threadsafe(self.notify_local, approval_id)

    def subscriber_count(self) -> int:
        """Number of distinct approval ids currently subscribed."""
        return len(self._waiters)

    def _waiters_for(self, approval_id: int) -> Iterable[asyncio.Event]:
        return tuple(self._waiters.get(approval_id, ()))


#: Process-wide notifier shared by the gatekeeper and approval API.
notifier = ApprovalNotifier()

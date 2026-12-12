"""Cross-replica wakeups for HITL approval decisions.

While a tool call waits for a human decision, the approver may be served by a
*different* gateway replica than the one blocked on the call. Naively polling
the ``tool_approvals`` table every second multiplies database load by the
number of in-flight approvals, which does not scale horizontally.

Instead the decision endpoints emit a Postgres ``NOTIFY`` (delivered on
commit) and every replica keeps a dedicated ``LISTEN`` connection that wakes
the matching local waiter immediately. A periodic fallback poll remains so a
dropped notification can never strand a caller.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from typing import Any

logger = logging.getLogger(__name__)

#: Postgres notification channel used to broadcast approval decisions.
CHANNEL = "mcp_gateway_approvals"


class ApprovalNotifier:
    """Fan out approval-decision notifications to local waiters.

    One instance is shared by the whole process: the approver endpoints emit
    the database notification, and the ``LISTEN`` task running here wakes any
    coroutine that subscribed to the same ``approval_id``.
    """

    def __init__(self) -> None:
        self._waiters: dict[int, set[asyncio.Event]] = {}
        self._connection: Any = None
        self._raw_driver: Any = None
        self._listener_task: asyncio.Task | None = None
        self._started = False
        self._loop: asyncio.AbstractEventLoop | None = None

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

    # --- lifecycle -------------------------------------------------------

    async def start(self, engine) -> None:
        """Open the dedicated LISTEN connection.

        Fail-open: if the listener cannot be established the waiters simply
        fall back to polling, so a startup problem never blocks the gateway.
        """
        if self._started:
            return
        self._loop = asyncio.get_running_loop()
        try:
            self._connection = await engine.connect()
            raw = await self._connection.get_raw_connection()
            driver = raw.driver_connection
            self._raw_driver = driver
            await driver.add_listener(CHANNEL, self._on_notification)
            self._started = True
            logger.info("HITL approval listener started on channel %s", CHANNEL)
        except Exception:  # noqa: BLE001 - degraded mode is acceptable
            logger.warning(
                "HITL approval listener unavailable; using fallback polling",
                exc_info=True,
            )
            await self._close_connection()

    async def stop(self) -> None:
        """Close the LISTEN connection and drop the listener."""
        self._started = False
        driver = self._raw_driver
        self._raw_driver = None
        if driver is not None:
            try:
                await driver.remove_listener(CHANNEL, self._on_notification)
            except Exception:  # noqa: BLE001
                pass
        await self._close_connection()
        self._waiters.clear()

    async def _close_connection(self) -> None:
        connection = self._connection
        self._connection = None
        if connection is not None:
            try:
                await connection.close()
            except Exception:  # noqa: BLE001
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
